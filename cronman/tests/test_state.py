import json

import pytest

from cronman.lib import state


def test_write_json_atomic_and_read(tmp_path):
    p = tmp_path / "nested" / "x.json"
    state.write_json(p, {"a": [1, 2]})
    assert state.read_json(p) == {"a": [1, 2]}
    assert sorted(f.name for f in p.parent.iterdir()) == ["x.json"]


def test_write_json_leaves_previous_file_on_failure(tmp_path, monkeypatch):
    p = tmp_path / "x.json"
    state.write_json(p, {"old": True})

    def boom(obj, f, **kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(state.json, "dump", boom)
    with pytest.raises(RuntimeError):
        state.write_json(p, {"new": True})
    assert state.read_json(p) == {"old": True}
    assert sorted(f.name for f in tmp_path.iterdir()) == ["x.json"]


def test_read_json_missing_returns_default(tmp_path):
    assert state.read_json(tmp_path / "nope.json", default=[]) == []


def test_append_jsonl_appends_lines(tmp_path):
    p = tmp_path / "logs" / "events.jsonl"
    state.append_jsonl(p, {"n": 1})
    state.append_jsonl(p, {"n": 2})
    lines = p.read_text().splitlines()
    assert [json.loads(line) for line in lines] == [{"n": 1}, {"n": 2}]
