"""Bounded subprocess runner for agent and tool invocations.

Why this exists: an agent (or a command it launches) can hang or print
unbounded output. A plain subprocess.run(capture_output=True) with no timeout
lets a stuck child hold the job lock forever and can grow the parent's heap
until it is OOM-killed.

run() therefore:
  * enforces a timeout and kills the child on expiry, returning a FakeTimeout
    (rc 124, like timeout(1)) instead of raising;
  * drains stdout/stderr in reader threads into a bounded tail sink, so a
    runaway child costs a constant amount of memory and the parent keeps the
    end of the output (where tracebacks and final answers live).
"""
from __future__ import annotations

import subprocess
import threading

# Maximum characters retained per output stream.
MAX_CAPTURE_CHARS = 4 * 1024 * 1024
# Characters of each stream replayed through the log callback.
LOG_TAIL_CHARS = 4000
# Pipe read size.
READ_CHARS = 65536


class FakeTimeout:
    """Stand-in result for a timed-out process (rc 124, like timeout(1))."""

    def __init__(self, timeout):
        self.returncode = 124
        self.stdout = ""
        self.stderr = f"timed out after {timeout}s"
        self.truncated_chars = 0


class _Tail:
    """Bounded text sink that retains exactly the last `limit` characters."""

    def __init__(self, limit=MAX_CAPTURE_CHARS):
        self.limit = limit
        self.dropped = 0
        self._parts: list[str] = []
        self._size = 0

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        self._parts.append(chunk)
        self._size += len(chunk)
        while len(self._parts) > 1 and self._size - len(self._parts[0]) >= self.limit:
            gone = self._parts.pop(0)
            self._size -= len(gone)
            self.dropped += len(gone)
        if self._size > self.limit:
            excess = self._size - self.limit
            self._parts[0] = self._parts[0][excess:]
            self._size = self.limit
            self.dropped += excess

    @property
    def text(self) -> str:
        return "".join(self._parts)


def _drain(stream, sink: _Tail) -> None:
    try:
        while True:
            chunk = stream.read(READ_CHARS)
            if not chunk:
                break
            sink.feed(chunk)
    finally:
        stream.close()


def run(cmd, cwd=None, log=None, input=None, timeout=None,
        limit=MAX_CAPTURE_CHARS):
    """Run cmd with bounded capture and timeout.

    Returns a CompletedProcess, or FakeTimeout when the timeout expires.
    """
    out_sink, err_sink = _Tail(limit), _Tail(limit)
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    readers = [
        threading.Thread(target=_drain, args=(proc.stdout, out_sink), daemon=True),
        threading.Thread(target=_drain, args=(proc.stderr, err_sink), daemon=True),
    ]
    for reader in readers:
        reader.start()
    if input is not None:
        try:
            proc.stdin.write(input)
            proc.stdin.close()
        except (BrokenPipeError, ValueError):
            pass
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        proc.wait()
        for reader in readers:
            reader.join(5)
        if log:
            log(f"TIMEOUT after {timeout}s: {' '.join(str(c) for c in cmd)[:200]}")
        return FakeTimeout(timeout)
    for reader in readers:
        reader.join(30)

    stdout, stderr = out_sink.text, err_sink.text
    if log:
        for name, sink in (("stdout", out_sink), ("stderr", err_sink)):
            if sink.dropped:
                log(f"WARNING: {name} truncated to the last {limit} chars "
                    f"({sink.dropped} dropped)")
        for out in (stdout, stderr):
            if out and out.strip():
                log(out.strip()[-LOG_TAIL_CHARS:])
    result = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    result.truncated_chars = out_sink.dropped + err_sink.dropped
    return result
