import pytest

from cronman.lib import env
from cronman.lib.env import ConfigError, Env, load_env_file, parse_env, runtime_root


def test_parse_env_basic_comments_and_export():
    text = "\n".join([
        "# comment",
        "",
        "A=1",
        "export B=two words",
        "C='single quoted # not comment'",
        'D="line\\nbreak" # trailing comment',
        "E=value # inline comment",
        "F=https://example.com/path#frag",
    ])
    assert parse_env(text) == {
        "A": "1",
        "B": "two words",
        "C": "single quoted # not comment",
        "D": "line\nbreak",
        "E": "value",
        "F": "https://example.com/path#frag",
    }


def test_parse_env_rejects_bad_lines():
    with pytest.raises(ConfigError):
        parse_env("NO_EQUALS_HERE")
    with pytest.raises(ConfigError):
        parse_env("1BAD=x")
    with pytest.raises(ConfigError):
        parse_env('A="unterminated')
    with pytest.raises(ConfigError):
        parse_env('A="x" trailing')


def test_load_env_file_does_not_override_existing_env(tmp_path, monkeypatch):
    import os
    cfg = tmp_path / "job.env"
    cfg.write_text("TEST_LOAD_FOO=from-file\nTEST_LOAD_BAR=from-file\n")
    monkeypatch.setenv("TEST_LOAD_FOO", "from-process")
    monkeypatch.delenv("TEST_LOAD_BAR", raising=False)
    try:
        load_env_file(cfg)
        assert os.environ["TEST_LOAD_FOO"] == "from-process"
        assert os.environ["TEST_LOAD_BAR"] == "from-file"
        load_env_file(cfg, override=True)
        assert os.environ["TEST_LOAD_FOO"] == "from-file"
    finally:
        os.environ.pop("TEST_LOAD_BAR", None)


def test_env_load_config_missing_ok(tmp_path):
    missing = tmp_path / "nope.env"
    with pytest.raises(FileNotFoundError):
        Env.load_config(missing)
    assert Env.load_config(missing, missing_ok=True) == {}


def test_config_values_are_not_shell_expanded(tmp_path):
    cfg = tmp_path / "job.env"
    cfg.write_text('CMD=$(touch /tmp/should-not-exist)\nPLAIN=${HOME}\n')
    values = parse_env(cfg.read_text())
    assert values["CMD"] == "$(touch /tmp/should-not-exist)"
    assert values["PLAIN"] == "${HOME}"


def test_runtime_root_precedence(tmp_path, monkeypatch):
    explicit = tmp_path / "explicit"
    env_root = tmp_path / "envroot"
    monkeypatch.setenv("CRONMAN_STATE_ROOT", str(env_root))
    assert runtime_root(str(explicit)) == explicit.resolve()
    assert runtime_root() == env_root.resolve()
    monkeypatch.delenv("CRONMAN_STATE_ROOT")
    assert runtime_root() == env.repo_root()
