"""Environment helpers and .env-style config loading.

Config files are parsed literally, never sourced by a shell: no variable
expansion, no command substitution. Existing process environment variables
win over config-file values unless override=True is passed explicitly.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_ESCAPES = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "\\": "\\",
    '"': '"',
}


class ConfigError(ValueError):
    """Raised for malformed .env-style configuration."""


def _unescape_double(text: str) -> str:
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            out.append(_ESCAPES.get(nxt, "\\" + nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _parse_quoted(value: str, lineno: int) -> str:
    quote = value[0]
    if quote == '"':
        buf = []
        i = 1
        while i < len(value):
            ch = value[i]
            if ch == "\\" and i + 1 < len(value):
                buf.append(ch)
                buf.append(value[i + 1])
                i += 2
                continue
            if ch == '"':
                break
            buf.append(ch)
            i += 1
        if i >= len(value) or value[i] != '"':
            raise ConfigError(f"line {lineno}: unterminated double quote")
        result = _unescape_double("".join(buf))
        rest = value[i + 1:].strip()
    else:
        end = value.find("'", 1)
        if end == -1:
            raise ConfigError(f"line {lineno}: unterminated single quote")
        result = value[1:end]
        rest = value[end + 1:].strip()
    if rest and not rest.startswith("#"):
        raise ConfigError(
            f"line {lineno}: unexpected characters after closing quote: {rest!r}")
    return result


def parse_env(content: str) -> dict[str, str]:
    """Parse .env-style text into a dict.

    Supported: blank lines, # comments on their own line, optional ``export``
    prefix, KEY=VALUE, single/double-quoted values (double quotes support
    \\n, \\r, \\t, \\\", \\\\ escapes), and whitespace-preceded trailing comments
    on unquoted values.
    """
    values: dict[str, str] = {}
    for lineno, raw in enumerate(content.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            raise ConfigError(f"line {lineno}: expected KEY=VALUE, got {raw!r}")
        key, _, raw_value = line.partition("=")
        key = key.strip()
        if not KEY_RE.match(key):
            raise ConfigError(f"line {lineno}: invalid key {key!r}")
        value = raw_value.strip()
        if not value or value.startswith("#"):
            values[key] = ""
            continue
        if value[0] in ("'", '"'):
            values[key] = _parse_quoted(value, lineno)
            continue
        # Strip an inline comment only when '#' is preceded by whitespace, so
        # URLs and values such as "abc#123" survive unchanged.
        for i, ch in enumerate(value):
            if ch == "#" and i > 0 and value[i - 1].isspace():
                value = value[:i].rstrip()
                break
        values[key] = value
    return values


def load_env_file(path, *, override: bool = False) -> dict[str, str]:
    """Parse one config file and apply it to os.environ. Returns the values."""
    p = Path(path)
    try:
        values = parse_env(p.read_text(encoding="utf-8"))
    except ConfigError as e:
        raise ConfigError(f"{p}: {e}") from None
    for key, value in values.items():
        if override or key not in os.environ:
            os.environ[key] = value
    return values


def repo_root() -> Path:
    """Checkout/package root: CRONMAN_ROOT wins, else this package's parent."""
    raw = os.environ.get("CRONMAN_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def runtime_root(state_root=None) -> Path:
    """Directory holding logs/ and state/.

    Explicit argument wins, then CRONMAN_STATE_ROOT, then the repo root.
    --state-root on the CLI is how callers isolate test or scratch runs.
    """
    if state_root is not None and str(state_root).strip():
        return Path(state_root).expanduser().resolve()
    raw = os.environ.get("CRONMAN_STATE_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return repo_root()


class Env:
    @staticmethod
    def setup() -> None:
        """Set HOME if missing and prepend optional CRONMAN_PATH_PREFIX."""
        os.environ.setdefault("HOME", os.path.expanduser("~"))
        prefix = os.environ.get("CRONMAN_PATH_PREFIX", "").strip()
        if not prefix:
            return
        current_parts = os.environ.get("PATH", "").split(os.pathsep)
        new_parts = [p for p in prefix.split(os.pathsep) if p and p not in current_parts]
        if new_parts:
            rest = os.environ.get("PATH", "")
            os.environ["PATH"] = os.pathsep.join(new_parts + ([rest] if rest else []))

    @staticmethod
    def load_config(*paths, override: bool = False, missing_ok: bool = False) -> dict[str, str]:
        """Load one or more .env-style config files into os.environ.

        Default precedence: existing process environment > config file.
        Pass override=True to let files replace already-set variables.
        """
        loaded: dict[str, str] = {}
        for path in paths:
            p = Path(path)
            if not p.exists() and missing_ok:
                continue
            loaded.update(load_env_file(p, override=override))
        return loaded
