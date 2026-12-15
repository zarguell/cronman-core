import subprocess
import sys
import time

from cronman.lib import agent as agent_mod
from cronman.lib.agent import Agent, extract_json
from cronman.lib.agentproc import FakeTimeout, run
from cronman.lib.agentproc import run as proc_run


def test_success_returns_completed_process():
    r = run([sys.executable, "-c", "print('ok')"])
    assert isinstance(r, subprocess.CompletedProcess)
    assert r.returncode == 0
    assert r.stdout.strip() == "ok"


def test_timeout_returns_rc124_without_raising():
    logs = []
    r = run([sys.executable, "-c", "import time; time.sleep(30)"],
            log=logs.append, timeout=0.2)
    assert isinstance(r, FakeTimeout)
    assert r.returncode == 124
    assert r.stdout == ""
    assert any("TIMEOUT after 0.2s" in m for m in logs)


def test_input_is_forwarded():
    r = run([sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"],
            input="hello\n")
    assert r.returncode == 0
    assert r.stdout == "HELLO\n\n"


def test_log_receives_tail_truncated_output():
    logs = []
    r = run([sys.executable, "-c", "print('x' * 5000)"], log=logs.append)
    assert r.returncode == 0
    assert len(logs) == 1
    assert logs[0] == "x" * 4000


def test_runaway_output_keeps_bounded_tail_and_reports_drop():
    logs = []
    r = proc_run(
        [sys.executable, "-c", "import sys; sys.stdout.write('h'*500+'t'*500)"],
        log=logs.append, limit=100,
    )
    assert r.returncode == 0
    assert r.stdout == "t" * 100
    assert r.truncated_chars == 900
    assert any("WARNING: stdout truncated to the last 100 chars" in m for m in logs)


def test_multi_chunk_runaway_is_exact():
    r = proc_run(
        [sys.executable, "-c",
         "import sys; sys.stdout.write('a'*100000+'b'*100000)"],
        limit=1024,
    )
    assert r.stdout == "b" * 1024
    assert r.truncated_chars == 200000 - 1024


def test_agent_timeout_returns_empty_stdout_and_logs(monkeypatch):
    monkeypatch.setattr(
        agent_mod, "_proc_run",
        lambda cmd, **kw: FakeTimeout(kw.get("timeout")),
    )
    logs = []
    assert Agent(cmd=f"{sys.executable} -c pass").run("hi", log=logs.append, timeout=5) == ""
    assert any("TIMEOUT after 5s" in line for line in logs)


def test_agent_uses_timeout_env(monkeypatch):
    seen = {}

    def fake(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, "out", "")

    monkeypatch.setattr(agent_mod, "_proc_run", fake)
    monkeypatch.setenv("AGENT_TIMEOUT", "42")
    monkeypatch.setenv("AGENT_MAX_OUTPUT_CHARS", "1234")
    assert Agent(cmd=f"{sys.executable} -c pass").run("hi") == "out"
    assert seen["timeout"] == 42
    assert seen["limit"] == 1234


def test_agent_cmd_template_substitutes_prompt(monkeypatch):
    seen = {}

    def fake(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "out", "")

    monkeypatch.setattr(agent_mod, "_proc_run", fake)
    Agent(cmd="myagent --json {prompt} --end").run("say hi")
    assert seen["cmd"] == ["myagent", "--json", "say hi", "--end"]


def test_agent_cmd_without_placeholder_appends_prompt(monkeypatch):
    seen = {}

    def fake(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "out", "")

    monkeypatch.setattr(agent_mod, "_proc_run", fake)
    Agent(cmd="myagent --json").run("say hi")
    assert seen["cmd"] == ["myagent", "--json", "say hi"]


def test_default_agent_adapter_argv(monkeypatch):
    seen = {}

    def fake(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "out", "")

    monkeypatch.setattr(agent_mod, "_proc_run", fake)
    monkeypatch.setenv("AGENT_BIN", "pi")
    monkeypatch.setenv("AGENT_PROVIDER", "p")
    monkeypatch.setenv("AGENT_MODEL", "m")
    monkeypatch.delenv("AGENT_CMD", raising=False)
    Agent().run("prompt text")
    assert seen["cmd"] == ["pi", "--provider", "p", "--model", "m", "-p", "prompt text"]


def test_agent_timeout_kills_real_child(monkeypatch):
    monkeypatch.setenv("AGENT_CMD", f"{sys.executable} -c \"import time; time.sleep(30)\"")
    started = time.monotonic()
    out = Agent().run("ignored", timeout=0.2)
    elapsed = time.monotonic() - started
    assert out == ""
    assert elapsed < 5


def test_extract_json():
    assert extract_json('prefix {"a": 1} suffix') == {"a": 1}
    assert extract_json("no json") is None
    assert extract_json("") is None
    assert extract_json("[1,2]") is None
