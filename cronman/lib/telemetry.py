"""Structured failure records plus an optional external hook.

A failure record is one JSON line appended to state/<job>/failures.jsonl:

    {ts, job, stage, err_class, detail, excerpt}

When CRONMAN_FAILURE_HOOK is set, the same record is sent as JSON on stdin to
that command. Recording a failure is best effort and never raises: a broken
state directory or hook must not mask the original error.
"""
from __future__ import annotations

import os

from . import state as _state
from .hooks import run_hook
from .job import iso_ts

MAX_EXCERPT_CHARS = 4000


def _hook_timeout() -> float:
    try:
        return float(os.environ.get("CRONMAN_FAILURE_HOOK_TIMEOUT", "15"))
    except ValueError:
        return 15.0


def _run_failure_hook(job, record: dict) -> None:
    command = os.environ.get("CRONMAN_FAILURE_HOOK", "").strip()
    if not command:
        return
    try:
        result = run_hook(command, record, timeout=_hook_timeout())
        if result.returncode != 0:
            tail = (result.stderr or "").strip()[-500:]
            try:
                job.log(f"failure hook exited rc={result.returncode}: {tail}")
            except Exception:
                pass
    except Exception as e:
        try:
            job.log(f"failure hook failed: {type(e).__name__}: {e}")
        except Exception:
            pass


def record_failure(job, stage: str, err_class: str, detail: str, excerpt: str = "") -> dict:
    """Append a failure record and invoke the optional hook. Never raises."""
    record = {
        "ts": iso_ts(),
        "job": job.name,
        "stage": stage,
        "err_class": err_class,
        "detail": detail,
        "excerpt": (excerpt or "")[-MAX_EXCERPT_CHARS:],
    }
    try:
        _state.append_jsonl(os.path.join(job.state_dir, "failures.jsonl"), record)
    except Exception as e:
        try:
            job.log(f"telemetry write failed: {type(e).__name__}: {e}")
        except Exception:
            pass
    _run_failure_hook(job, record)
    return record
