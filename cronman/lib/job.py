"""Job scaffolding: single-instance flock, logs, stage markers, safe_run.

Every scheduled job gets one lock, an append-only log per UTC day with a
stable latest.log symlink, and optional stage markers. Stage markers let the
next run detect a hard kill (OOM, reboot): the marker survives, and
pop_interrupted() turns it into a failure record.
"""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import tempfile
import traceback

from . import state as _state
from .env import runtime_root

# How long a lock may be held before contention is reported as a stuck holder.
STALE_LOCK_H = 24.0
# Re-report the same stuck holder at most this often.
STALE_LOCK_WARN_H = 6.0


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def today() -> str:
    return utc_now().strftime("%Y-%m-%d")


def iso_ts() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def lock_dir() -> str:
    """Directory for lock files. Override with CRONMAN_LOCK_DIR (tests/scratch)."""
    return os.environ.get("CRONMAN_LOCK_DIR", "").strip() or tempfile.gettempdir()


def lock_file(name: str) -> str:
    d = lock_dir()
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{name}.lock")


def _read_holder(fh) -> dict:
    try:
        fh.seek(0)
        raw = fh.read()
        data = json.loads(raw) if raw.strip() else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _warn_stale_holder(job, holder: dict, label: str | None = None) -> None:
    """Log and record a failure when the lock holder is far past its window."""
    since_raw = holder.get("since")
    if not since_raw:
        return
    try:
        since = datetime.datetime.strptime(
            str(since_raw), "%Y-%m-%dT%H:%M:%SZ"
        ).replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return
    age_h = (utc_now() - since).total_seconds() / 3600.0
    limit = _env_float("CRONMAN_STALE_LOCK_H", STALE_LOCK_H)
    if age_h < limit:
        return

    pid = holder.get("pid")
    name = label or job.name
    msg = (f"STUCK: {name} lock held by pid {pid} for {age_h:.1f}h "
           f"(since {since_raw}, stale limit {limit:g}h)")
    marker = os.path.join(job.state_dir, "stale-lock.json")
    try:
        prev = _state.read_json(marker) or {}
    except Exception:
        prev = {}
    if isinstance(prev, dict) and prev.get("pid") == pid and prev.get("since") == since_raw:
        try:
            warned = datetime.datetime.strptime(
                str(prev.get("warned")), "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=datetime.timezone.utc)
            if (utc_now() - warned).total_seconds() < STALE_LOCK_WARN_H * 3600:
                return
        except ValueError:
            pass
    job.log(msg)
    try:
        _state.write_json(marker, {"pid": pid, "since": since_raw, "warned": iso_ts()})
    except OSError:
        pass
    try:
        from .telemetry import record_failure
        record_failure(job, "lock", "StaleLockHeld", msg[:500])
    except Exception:
        pass


def acquire(job, label: str | None = None):
    """Try a non-blocking exclusive flock for a job.

    Returns (file_handle, acquired). On contention the handle still refers to
    the same open file so holder metadata can be inspected.
    """
    path = lock_file(job.name)
    fh = os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o666), "r+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _warn_stale_holder(job, _read_holder(fh), label=label)
        return fh, False
    except OSError:
        fh.close()
        raise
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({
            "pid": os.getpid(),
            "job": job.name,
            "since": iso_ts(),
            "label": label or job.name,
        }))
        fh.flush()
    except OSError:
        pass  # metadata is diagnostic only; the lock is what matters
    return fh, True


class Job:
    """Per-job log and state paths plus the single-instance lock."""

    def __init__(self, name: str, root=None):
        self.name = name
        self.root = str(runtime_root(root))
        self.log_dir = os.path.join(self.root, "logs", name)
        self.state_dir = os.path.join(self.root, "state", name)
        # State dir is created lazily by write_json/append_jsonl so a dry run
        # does not have to create it.
        os.makedirs(self.log_dir, exist_ok=True)
        self.log_path = os.path.join(self.log_dir, f"{today()}.log")
        self._lock_fd = None
        self._link_latest()

    def state_path(self, *parts) -> str:
        return os.path.join(self.state_dir, *parts)

    def _link_latest(self) -> None:
        """Atomically point latest.log at today's file; best effort."""
        latest = os.path.join(self.log_dir, "latest.log")
        target = os.path.basename(self.log_path)
        try:
            if os.path.islink(latest) and os.readlink(latest) == target:
                return
        except OSError:
            pass
        tmp = f"{latest}.{os.getpid()}.tmp"
        try:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            os.symlink(target, tmp)
            os.replace(tmp, latest)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def log(self, msg: str) -> None:
        os.makedirs(self.log_dir, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(f"{iso_ts()} {msg}\n")

    def run_guarded(self) -> bool:
        """Acquire this job's lock; return False if another run holds it."""
        self._lock_fd, ok = acquire(self)
        if not ok:
            try:
                self._lock_fd.close()
            except OSError:
                pass
            self._lock_fd = None
            self.log("SKIP: already running")
            return False
        return True

    def release(self) -> None:
        """Release the lock held by run_guarded(), if any."""
        if self._lock_fd is not None:
            try:
                self._lock_fd.close()
            except OSError:
                pass
            self._lock_fd = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False

    @property
    def _run_state_path(self) -> str:
        return self.state_path("run-state.json")

    def mark_stage(self, stage: str) -> None:
        """Record the currently executing stage so a hard kill leaves a trace."""
        _state.write_json(self._run_state_path, {"ts": iso_ts(), "stage": stage})

    def clear_run_state(self) -> None:
        """Remove the stage marker after a clean finish."""
        try:
            os.unlink(self._run_state_path)
        except FileNotFoundError:
            pass

    def pop_interrupted(self):
        """Return {ts, stage} if the previous run died mid-stage, else None.

        Consumes the marker either way.
        """
        try:
            rec = _state.read_json(self._run_state_path)
        except (json.JSONDecodeError, ValueError):
            self.clear_run_state()
            return {"ts": None, "stage": "unknown"}
        if rec:
            self.clear_run_state()
            return rec
        return None


def safe_run(job, fn, notifier=None, priority: int = 3):
    """Run fn(); on uncaught exception log, notify, record failure, re-raise."""
    try:
        return fn()
    except Exception as e:
        job.log(f"FATAL {type(e).__name__}: {e}")
        if notifier is not None:
            try:
                notifier.notify(f"{job.name} failed: {e}", job.name, priority)
            except Exception:
                job.log("alert send failed")
        try:
            from .telemetry import record_failure
            record_failure(job, "main", type(e).__name__, str(e),
                           excerpt=traceback.format_exc())
        except Exception:
            job.log("telemetry emit failed")
        raise
