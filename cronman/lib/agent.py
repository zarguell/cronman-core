"""Bounded agent invocation.

Default adapter targets a pi-style CLI:

    <AGENT_BIN> [--provider P] [--model M] -p <prompt>

Override the whole command with AGENT_CMD when using another agent CLI.
`{prompt}` is replaced with the prompt as a single argument; if the template
has no placeholder, the prompt is appended as the final argument.

Environment settings:
  AGENT_BIN               binary for the default adapter (default: pi)
  AGENT_PROVIDER          optional --provider value
  AGENT_MODEL             optional --model value
  AGENT_CMD               full command template, replaces the default adapter
  AGENT_TIMEOUT           timeout in seconds (default: 600)
  AGENT_MAX_OUTPUT_CHARS  retained tail per stream (default: 4 Mi chars)

Every call is bounded: a timeout returns "" (after logging TIMEOUT) rather
than raising, so callers keep one empty-output path.
"""
from __future__ import annotations

import json
import os
import re
import shlex

from .agentproc import LOG_TAIL_CHARS, MAX_CAPTURE_CHARS
from .agentproc import run as _proc_run

DEFAULT_AGENT_TIMEOUT = 600
DEFAULT_AGENT_BIN = "pi"


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def extract_json(text) -> dict | None:
    """Extract the outermost JSON object from an agent reply, or None."""
    if not text:
        return None
    match = re.search(r"\{.*\}", str(text), re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group())
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


class Agent:
    def __init__(self, provider=None, model=None, bin=None, cmd=None):
        self.bin = bin or os.environ.get("AGENT_BIN") or DEFAULT_AGENT_BIN
        self.provider = (
            provider if provider not in (None, "")
            else os.environ.get("AGENT_PROVIDER", "")
        )
        self.model = (
            model if model not in (None, "")
            else os.environ.get("AGENT_MODEL", "")
        )
        self.cmd = cmd if cmd is not None else os.environ.get("AGENT_CMD", "")

    def build_command(self, prompt: str) -> list[str]:
        if self.cmd.strip():
            argv = shlex.split(self.cmd)
            if not argv:
                raise ValueError("AGENT_CMD is empty after parsing")
            replaced = False
            out = []
            for token in argv:
                if "{prompt}" in token:
                    out.append(token.replace("{prompt}", prompt))
                    replaced = True
                else:
                    out.append(token)
            if not replaced:
                out.append(prompt)
            return out
        argv = [self.bin]
        if self.provider:
            argv += ["--provider", self.provider]
        if self.model:
            argv += ["--model", self.model]
        argv += ["-p", prompt]
        return argv

    def run(self, prompt: str, log=None, timeout=None, limit=None) -> str:
        """Run the agent; return stdout ("" on timeout). Caller handles failures."""
        if timeout is None:
            timeout = _float_env("AGENT_TIMEOUT", DEFAULT_AGENT_TIMEOUT)
        if limit is None:
            limit = _int_env("AGENT_MAX_OUTPUT_CHARS", MAX_CAPTURE_CHARS)
        argv = self.build_command(prompt)
        result = _proc_run(argv, log=log, timeout=timeout, limit=limit)
        if getattr(result, "returncode", 0) == 124:
            if log:
                log(f"TIMEOUT after {timeout}s: agent produced no output "
                    f"({os.path.basename(str(argv[0]))})")
            return ""
        if log and getattr(result, "stderr", ""):
            log(result.stderr.strip()[-LOG_TAIL_CHARS:])
        if getattr(result, "returncode", 0) != 0 and log:
            log(f"agent exited rc={result.returncode}")
        return result.stdout or ""
