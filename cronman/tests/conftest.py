"""Test fixtures: isolated lock dir per test and a scratch state directory."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def _isolated_locks(tmp_path_factory, monkeypatch):
    """Never contend with real jobs' locks on /tmp."""
    d = tmp_path_factory.mktemp("locks")
    monkeypatch.setenv("CRONMAN_LOCK_DIR", str(d))


@pytest.fixture
def state_root(tmp_path):
    d = tmp_path / "runtime"
    d.mkdir()
    return d
