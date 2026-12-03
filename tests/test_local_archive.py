import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from stampmem.archive import LocalArchive


def archive_file(folder, conversation, messages):
    folder.mkdir()
    file = folder / "chat.json"
    file.write_text(json.dumps({"conversation": conversation, "messages": messages},
                               ensure_ascii=False), encoding="utf-8")
    return file


def test_two_imports_live_write_and_index_rebuild_across_processes(tmp_path):
    first = archive_file(tmp_path / "old", "迁移", [
        {"id": "m1", "text": "  原始消息\n数据库锁。\n", "observed_at": "2025-11-01T00:30:00+08:00",
         "event_time": "2025-03"},
        {"id": "m2", "text": "只知道月份", "period": "2025-11"},
    ])
    second = archive_file(tmp_path / "other", "迁移", [{"id": "m1", "text": "日期未知"}])
    path = tmp_path / "archive.sqlite3"
    index = tmp_path / "dates.sqlite3"
    store = LocalArchive(path, project="demo")
    assert store.import_file(first) == 2
    assert store.import_file(second) == 1
    assert store.import_file(first) == store.import_file(second) == 0
    options = dict(source="host", conversation="新讨论", message="live", text="刚刚确认方案。")
    live_id = store.write(**options)
    live = store.read(live_id)
    assert store.write(**options) == live_id
    assert live["observed_time"]["basis"] == "capture"
    assert store.read(live_id) == live
    original = store.find_source(source=str(first), conversation="迁移", message="m1")
    unknown = store.find_source(source=str(second), conversation="迁移", message="m1")
    assert original["id"] != unknown["id"]
    assert unknown["observed_time"] is None
    assert LocalArchive(path, project="other").read(original["id"]) is None
    store.rebuild_date_index(index)
    assert original["id"] in store.find_observed(index, "2025-11-01")
    assert original["id"] not in store.find_observed(index, "2025-10-31")
    assert unknown["id"] not in store.find_observed(index, "2025-11-01")
    expected = store.find_observed(index, "2025-11-01")
    index.unlink()
    code = """
import json, sys
from stampmem.archive import LocalArchive
db, ix, rid = sys.argv[1:]
archive = LocalArchive(db, project="demo")
archive.rebuild_date_index(ix)
print(json.dumps([archive.read(rid), archive.find_observed(ix, "2025-11-01")]))
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    proc = subprocess.run([sys.executable, "-c", code, str(path), str(index), original["id"]],
                          capture_output=True, text=True, check=True, env=env)
    reopened, rebuilt = json.loads(proc.stdout)
    assert reopened == original
    assert reopened["text"] == "  原始消息\n数据库锁。\n"
    assert reopened["observed_time"]["value"] == "2025-11-01T00:30:00+08:00"
    assert reopened["event_time"]["start"] == "2025-03-01"
    assert reopened["event_time"]["end"] == "2025-03-31"
    assert rebuilt == expected


def test_index_detects_new_revision_and_keeps_old_original(tmp_path):
    store = LocalArchive(tmp_path / "archive.db", project="demo")
    index = tmp_path / "index.db"
    first = store.write(source="host", conversation="chat", message=1, text="old",
                        observed_at="2025-01-01")
    store.rebuild_date_index(index)
    second = store.write(source="host", conversation="chat", message=1, text="revised",
                         observed_at="2025-01-02")
    with pytest.raises(ValueError, match="revision"):
        store.find_observed(index, "2025-01-02")
    store.rebuild_date_index(index)
    assert store.find_observed(index, "2025-01-01") == []
    assert store.find_observed(index, "2025-01-02") == [second]
    assert store.read(first)["text"] == "old"
    assert store.find_source(source="host", conversation="chat", message=1)["id"] == second
    other_archive = LocalArchive(tmp_path / "other.db", project="demo")
    with pytest.raises(ValueError, match="refusing"):
        store.rebuild_date_index(other_archive.path)
