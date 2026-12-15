import json
import os

import pytest

from cronman.lib import job as job_mod
from cronman.lib.job import Job, acquire, safe_run
from cronman.lib.telemetry import record_failure


def test_latest_log_symlink_points_at_todays_file(state_root):
    job = Job("demo", root=state_root)
    latest = os.path.join(job.log_dir, "latest.log")
    assert os.path.islink(latest)
    assert os.readlink(latest) == os.path.basename(job.log_path)


def test_latest_log_survives_concurrent_winner(state_root, monkeypatch):
    job = Job("demo", root=state_root)
    latest = os.path.join(job.log_dir, "latest.log")
    os.unlink(latest)
    real_symlink = os.symlink
    winner = "2099-01-01.log"

    def racing(src, dst, *a, **kw):
        try:
            real_symlink(winner, latest)
        except FileExistsError:
            pass
        return real_symlink(src, dst, *a, **kw)

    monkeypatch.setattr(job_mod.os, "symlink", racing)
    job._link_latest()
    assert os.readlink(latest) == os.path.basename(job.log_path)


def test_latest_log_failure_never_breaks_job(state_root, monkeypatch):
    job = Job("demo", root=state_root)
    os.unlink(os.path.join(job.log_dir, "latest.log"))

    def broken(*a, **kw):
        raise OSError("read-only file system")

    monkeypatch.setattr(job_mod.os, "symlink", broken)
    job._link_latest()


def test_log_appends_timestamped_lines(state_root):
    job = Job("demo", root=state_root)
    job.log("hello")
    job.log("world")
    lines = open(job.log_path).read().splitlines()
    assert len(lines) == 2 and lines[0].endswith(" hello")


def test_run_guarded_excludes_second_instance(state_root):
    first = Job("demo", root=state_root)
    second = Job("demo", root=state_root)
    assert first.run_guarded() is True
    try:
        assert second.run_guarded() is False
        assert "SKIP: already running" in open(second.log_path).read()
    finally:
        first.release()


def test_lock_released_allows_rerun(state_root):
    first = Job("demo", root=state_root)
    assert first.run_guarded() is True
    first.release()
    second = Job("demo", root=state_root)
    assert second.run_guarded() is True
    second.release()


def test_lock_file_records_holder(state_root):
    job = Job("demo", root=state_root)
    assert job.run_guarded() is True
    try:
        holder = json.loads(open(job_mod.lock_file("demo")).read())
        assert holder["job"] == "demo"
        assert holder["pid"] == os.getpid()
    finally:
        job.release()


def test_stage_marker_roundtrip_and_interruption(state_root):
    job = Job("demo", root=state_root)
    assert job.pop_interrupted() is None
    job.mark_stage("fetch")
    interrupted = job.pop_interrupted()
    assert interrupted["stage"] == "fetch"
    assert job.pop_interrupted() is None


def test_safe_run_success_returns_value_without_alert():
    class J:
        name = "demo"
        logs = []

        def log(self, msg):
            self.logs.append(msg)

        def __init__(self):
            self.state_dir = None

    job = J()
    called = []
    notifier = type("N", (), {"notify": lambda self, *a, **k: called.append(a)})()
    assert safe_run(job, lambda: 42, notifier=notifier) == 42
    assert called == []


def test_safe_run_records_failure_notifies_and_reraises(state_root):
    job = Job("demo", root=state_root)

    class Notifier:
        def __init__(self):
            self.calls = []

        def notify(self, msg, title, priority):
            self.calls.append((msg, title, priority))

    notifier = Notifier()
    with pytest.raises(ZeroDivisionError):
        safe_run(job, lambda: 1 / 0, notifier=notifier, priority=8)
    assert notifier.calls and notifier.calls[0][1] == "demo"
    assert notifier.calls[0][2] == 8
    recs = [json.loads(line) for line in
            open(job.state_path("failures.jsonl")).read().splitlines()]
    assert recs[-1]["err_class"] == "ZeroDivisionError"
    assert recs[-1]["stage"] == "main"
    assert "ZeroDivisionError" in open(job.log_path).read()


def test_acquire_standalone_returns_false_when_held(state_root):
    job = Job("demo", root=state_root)
    fh, ok = acquire(job)
    assert ok is True
    try:
        _fh2, ok2 = acquire(job)
        assert ok2 is False
    finally:
        fh.close()


def test_telemetry_hook_receives_record(state_root, tmp_path, monkeypatch):
    job = Job("demo", root=state_root)
    hook_out = tmp_path / "hook.json"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ncat > {hook_out}\n")
    hook.chmod(0o755)
    monkeypatch.setenv("CRONMAN_FAILURE_HOOK", str(hook))
    record_failure(job, "stage-a", "Boom", "detail text", "trace")
    payload = json.loads(hook_out.read_text())
    assert payload["job"] == "demo"
    assert payload["stage"] == "stage-a"
    assert payload["err_class"] == "Boom"
    assert payload["detail"] == "detail text"


def test_telemetry_records_even_when_hook_is_broken(state_root, monkeypatch):
    job = Job("demo", root=state_root)
    monkeypatch.setenv("CRONMAN_FAILURE_HOOK", "/nonexistent/hook-binary")
    rec = record_failure(job, "s", "E", "d")
    assert rec["err_class"] == "E"
    lines = open(job.state_path("failures.jsonl")).read().splitlines()
    assert len(lines) == 1
