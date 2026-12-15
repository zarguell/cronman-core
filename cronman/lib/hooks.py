"""Bounded external command hooks configured by environment variables.

Commands are split with shlex and executed without a shell; the payload is
passed as JSON on stdin. Hooks are optional integrations (notifications,
alerting, ticketing) and must never take a job down when absent or broken.
"""
from __future__ import annotations

import json
import shlex
import subprocess


def run_hook(command: str, payload: dict, timeout: float = 15.0) -> subprocess.CompletedProcess:
    argv = shlex.split(command)
    if not argv:
        raise ValueError("hook command is empty")
    return subprocess.run(
        argv,
        input=json.dumps(payload),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
    )
