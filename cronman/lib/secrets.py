"""Minimal secret lookup abstraction.

Lookup order:
  1. The secret's environment variable, if set and non-empty.
  2. CRONMAN_SECRET_CMD, an optional external command that prints the secret.
     The secret name is appended as the final argument unless the command
     contains a ``{name}`` placeholder.

Successful external lookups are cached in-process. Transient failures are
retried; a final failure raises SecretError. Secret values are never logged.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import time

ATTEMPTS = 3
DELAY_SECONDS = 2.0
COMMAND_TIMEOUT_SECONDS = 30.0


class SecretError(RuntimeError):
    pass


def _command_timeout() -> float:
    try:
        return float(os.environ.get("CRONMAN_SECRET_TIMEOUT", COMMAND_TIMEOUT_SECONDS))
    except ValueError:
        return COMMAND_TIMEOUT_SECONDS


class Secrets:
    _cache: dict[str, str] = {}

    @classmethod
    def clear_cache(cls) -> None:
        cls._cache.clear()

    @classmethod
    def get(cls, name: str, attempts: int = ATTEMPTS, delay: float = DELAY_SECONDS) -> str:
        if attempts < 1:
            raise ValueError("attempts must be >= 1")

        env_value = os.environ.get(name)
        if env_value:
            return env_value
        if name in cls._cache:
            return cls._cache[name]

        template = os.environ.get("CRONMAN_SECRET_CMD", "").strip()
        if not template:
            raise SecretError(
                f"secret {name!r} is not set in the environment and "
                "CRONMAN_SECRET_CMD is not configured")
        argv = shlex.split(template)
        if not argv:
            raise SecretError("CRONMAN_SECRET_CMD parsed to an empty command")
        if any("{name}" in part for part in argv):
            argv = [part.replace("{name}", name) for part in argv]
        else:
            argv.append(name)

        last_error = None
        for attempt in range(1, attempts + 1):
            try:
                result = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=_command_timeout(),
                )
                value = result.stdout.strip()
                if value:
                    cls._cache[name] = value
                    return value
                last_error = SecretError(f"command {argv[0]!r} returned empty output")
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as e:
                last_error = e
            if attempt < attempts:
                time.sleep(delay)
        raise SecretError(
            f"secret {name!r} lookup failed after {attempts} attempt(s): {last_error}"
        ) from last_error
