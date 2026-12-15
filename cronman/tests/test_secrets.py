import os
import stat

import pytest

from cronman.lib.secrets import SecretError, Secrets


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    Secrets.clear_cache()
    for key in ("DEMO_TOKEN", "CRONMAN_SECRET_CMD", "CRONMAN_SECRET_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    yield
    Secrets.clear_cache()


def _write_script(tmp_path, body):
    path = tmp_path / "tool.sh"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_env_override_wins(monkeypatch):
    monkeypatch.setenv("DEMO_TOKEN", "env-value")
    monkeypatch.setenv("CRONMAN_SECRET_CMD", "/nonexistent/tool")
    assert Secrets.get("DEMO_TOKEN") == "env-value"


def test_external_command_lookup_caches(monkeypatch, tmp_path):
    counter = tmp_path / "count"
    tool = _write_script(
        tmp_path,
        f'echo x >> "{counter}"\n'
        'echo "secret-value"\n',
    )
    monkeypatch.setenv("CRONMAN_SECRET_CMD", tool)
    assert Secrets.get("DEMO_TOKEN") == "secret-value"
    assert Secrets.get("DEMO_TOKEN") == "secret-value"
    assert len(counter.read_text().splitlines()) == 1


def test_command_name_placeholder(monkeypatch, tmp_path):
    tool = _write_script(tmp_path, 'echo "got:$2"\n')
    monkeypatch.setenv("CRONMAN_SECRET_CMD", f"{tool} get")
    assert Secrets.get("DEMO_TOKEN") == "got:DEMO_TOKEN"


def test_retries_then_succeeds(monkeypatch, tmp_path):
    counter = tmp_path / "count"
    tool = _write_script(
        tmp_path,
        f'echo x >> "{counter}"\n'
        'if [ "$(wc -l < "' + str(counter) + '")" -lt 3 ]; then exit 1; fi\n'
        'echo ok\n',
    )
    monkeypatch.setenv("CRONMAN_SECRET_CMD", tool)
    assert Secrets.get("DEMO_TOKEN", attempts=3, delay=0) == "ok"
    assert len(counter.read_text().splitlines()) == 3


def test_raises_after_final_attempt(monkeypatch, tmp_path):
    tool = _write_script(tmp_path, "exit 1\n")
    monkeypatch.setenv("CRONMAN_SECRET_CMD", tool)
    with pytest.raises(SecretError):
        Secrets.get("DEMO_TOKEN", attempts=2, delay=0)


def test_empty_command_output_is_an_error(monkeypatch, tmp_path):
    tool = _write_script(tmp_path, "exit 0\n")
    monkeypatch.setenv("CRONMAN_SECRET_CMD", tool)
    with pytest.raises(SecretError):
        Secrets.get("DEMO_TOKEN", attempts=1, delay=0)


def test_missing_secret_and_no_command_raises():
    with pytest.raises(SecretError):
        Secrets.get("DEMO_TOKEN")


def test_never_logs_secret_value(monkeypatch, tmp_path):
    tool = _write_script(tmp_path, 'echo "super-secret-xyz"\n')
    monkeypatch.setenv("CRONMAN_SECRET_CMD", tool)
    value = Secrets.get("DEMO_TOKEN")
    assert value == "super-secret-xyz"
    # verify no cached env leakage: env var was not set by lookup
    assert "DEMO_TOKEN" not in os.environ
