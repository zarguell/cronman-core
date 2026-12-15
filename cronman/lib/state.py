"""Atomic JSON and JSONL state helpers.

Writes never leave a live file half-written: JSON goes to a temp file in the
same directory and is swapped in with os.replace(); JSONL appends flush and
fsync before returning.
"""
from __future__ import annotations

import json
import os
import tempfile


def _parent(path) -> str:
    return os.path.dirname(os.path.abspath(os.fspath(path)))


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path, data) -> None:
    d = _parent(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_jsonl(path, record) -> None:
    d = _parent(path)
    os.makedirs(d, exist_ok=True)
    line = json.dumps(record)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()
        os.fsync(f.fileno())
