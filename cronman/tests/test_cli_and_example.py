import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from cronman import cli
from cronman.jobs import example as example_job
from cronman.lib.job import Job

ROOT = Path(__file__).resolve().parents[2]


def _run_cli(*args, env=None):
    full = dict(os.environ)
    full["PYTHONPATH"] = str(ROOT)
    if env:
        full.update(env)
    return subprocess.run(
        [sys.executable, "-m", "cronman.cli", *args],
        capture_output=True, text=True, env=full, cwd=str(ROOT),
    )


def test_cli_list_includes_example():
    r = _run_cli("list")
    assert r.returncode == 0
    assert "example" in r.stdout.splitlines()


def test_cli_unknown_job_exits_2():
    r = _run_cli("run", "not-a-job")
    assert r.returncode == 2
    assert "unknown job" in r.stderr


def test_cli_example_dry_run_writes_no_job_state(tmp_path):
    runtime = tmp_path / "runtime"
    locks = tmp_path / "locks"
    r = _run_cli(
        "run", "example", "--dry-run", "--state-root", str(runtime),
        env={"CRONMAN_LOCK_DIR": str(locks)},
    )
    assert r.returncode == 0, r.stderr
    assert "would record run #1" in r.stdout
    assert not (runtime / "state" / "example" / "state.json").exists()
    assert not (runtime / "state" / "example" / "history.jsonl").exists()
    log = runtime / "logs" / "example" / "latest.log"
    assert log.is_symlink()
    content = log.read_text()
    assert "[dry-run]" in content


def test_bin_cronman_shim_dry_run(tmp_path):
    runtime = tmp_path / "runtime"
    locks = tmp_path / "locks"
    env = dict(os.environ)
    env["CRONMAN_LOCK_DIR"] = str(locks)
    r = subprocess.run(
        [str(ROOT / "bin" / "cronman"), "run", "example", "--dry-run",
         "--state-root", str(runtime)],
        capture_output=True, text=True, env=env, cwd=str(tmp_path),
    )
    assert r.returncode == 0, r.stderr
    assert "would record run #1" in r.stdout


def test_example_runs_deterministically_and_skips_same_day(tmp_path):
    runtime = tmp_path / "runtime"
    locks = tmp_path / "locks"
    env = {"CRONMAN_LOCK_DIR": str(locks), "EXAMPLE_AGENT_ENABLED": "0"}
    first = _run_cli("run", "example", "--state-root", str(runtime), env=env)
    assert first.returncode == 0, first.stderr
    state = json.loads((runtime / "state" / "example" / "state.json").read_text())
    assert state["runs"] == 1
    assert state["last_run_date"]
    assert not (runtime / "state" / "example" / "agent-summary.json").exists()
    second = _run_cli("run", "example", "--state-root", str(runtime), env=env)
    assert second.returncode == 0
    assert "skipped" in second.stdout
    third = _run_cli("run", "example", "--force", "--state-root", str(runtime), env=env)
    assert third.returncode == 0
    state = json.loads((runtime / "state" / "example" / "state.json").read_text())
    assert state["runs"] == 2
    history = (runtime / "state" / "example" / "history.jsonl").read_text().splitlines()
    assert len(history) == 2


def test_example_stage_filter(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("EXAMPLE_AGENT_ENABLED", "1")
    monkeypatch.setenv("EXAMPLE_GREETING", "hello")
    rc = example_job.main(stage="deterministic", state_root=str(runtime), force=True)
    assert rc == 0
    assert (runtime / "state" / "example" / "state.json").exists()
    assert example_job.main(stage="bogus", state_root=str(runtime)) == 2


def test_example_agent_step_uses_bounded_agent(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("EXAMPLE_AGENT_ENABLED", "1")
    monkeypatch.setenv("AGENT_CMD", f"{sys.executable} -c \"import sys; print('agent-ok')\"")
    monkeypatch.setenv("AGENT_TIMEOUT", "10")
    rc = example_job.main(state_root=str(runtime), force=True)
    assert rc == 0
    summary = json.loads(
        (runtime / "state" / "example" / "agent-summary.json").read_text())
    assert summary["summary"] == "agent-ok"


def test_example_agent_timeout_does_not_fail_job(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("EXAMPLE_AGENT_ENABLED", "1")
    monkeypatch.setenv("AGENT_CMD", f"{sys.executable} -c \"import time; time.sleep(30)\"")
    monkeypatch.setenv("AGENT_TIMEOUT", "0.2")
    rc = example_job.main(state_root=str(runtime), force=True)
    assert rc == 0
    assert not (runtime / "state" / "example" / "agent-summary.json").exists()
    assert "TIMEOUT" in (runtime / "logs" / "example" / "latest.log").read_text()


def test_example_lock_exclusion(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    holder = Job("example", root=runtime)
    assert holder.run_guarded() is True
    try:
        rc = example_job.main(state_root=str(runtime), force=True)
        assert rc == 0
        assert not (runtime / "state" / "example" / "state.json").exists()
        assert "SKIP: already running" in (runtime / "logs" / "example" / "latest.log").read_text()
    finally:
        holder.release()


def test_cli_crash_net_stays_inside_state_root(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("CRONMAN_ROOT", str(tmp_path / "prod"))
    cli._record_crash("example", ValueError("boom"), str(runtime))
    p = runtime / "state" / "example" / "failures.jsonl"
    assert p.exists()
    rec = json.loads(p.read_text().splitlines()[-1])
    assert rec["err_class"] == "ValueError"
    assert not (tmp_path / "prod" / "state").exists()


def test_deploy_renders_templates_to_dest(tmp_path):
    dest = tmp_path / "cron.d"
    dest.mkdir()
    env = dict(os.environ)
    env["CRONMAN_ROOT"] = str(ROOT)
    log_dir = ROOT / "logs" / "example"
    created = not log_dir.exists()
    try:
        r = subprocess.run(
            [str(ROOT / "deploy.sh"), "--dest", str(dest)],
            capture_output=True, text=True, env=env,
        )
        assert r.returncode == 0, r.stderr
        rendered = (dest / "example").read_text()
        assert "{{" not in rendered
        assert "cronman run example" in rendered
        assert log_dir.is_dir()
    finally:
        if created:
            shutil.rmtree(ROOT / "logs", ignore_errors=True)
