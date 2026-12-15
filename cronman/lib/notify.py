"""Optional notification hook.

Set CRONMAN_NOTIFY_CMD to an executable (or command string) to receive JSON on
stdin: {"title": ..., "priority": ..., "message": ...}. With no hook
configured, notify() is a quiet no-op returning False. The transport is
deliberately left to the operator (webhook POST, mail, chat bot...).
"""
from __future__ import annotations

import os

from .hooks import run_hook


class Notifier:
    def __init__(self, default_title: str = "cronman"):
        self.default_title = default_title

    def notify(self, msg: str, title: str | None = None, priority: int = 3) -> bool:
        command = os.environ.get("CRONMAN_NOTIFY_CMD", "").strip()
        if not command:
            return False
        payload = {
            "title": title or self.default_title,
            "priority": priority,
            "message": msg,
        }
        try:
            result = run_hook(command, payload, timeout=10)
            return result.returncode == 0
        except Exception:
            return False
