import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from stampmem.archive import LocalArchive
from stampmem.local_vector import IncrementalVectorMemory, LocalVectorMemory
from stampmem.time_query import resolve_period, route_search


def test_time_router_uses_calendar_or_host_content_search(tmp_path):
    assert resolve_period("前天做了什么", reference_day="2025-04-01") == "2025-03-30"
    assert resolve_period("三月份做了什么", month_year=2025) == "2025-03"
    assert resolve_period("2025年三月份做了什么") == "2025-03"
    assert resolve_period("前天还是三月份", reference_day="2025-04-01", month_year=2025) is None
    archive = LocalArchive(tmp_path / "archive.db", project="demo")
    dates = tmp_path / "dates.db"
    archive.write(source="host", conversation="chat", message="one", text="数据库迁移原因",
                  observed_at="2025-11-21", event_time="2025-03-30")
    archive.write(source="host", conversation="chat", message="two", text="数据库检查",
                  observed_at="2025-03-30", event_time="2025-04-02")
    memory = LocalVectorMemory(archive, tmp_path / "vectors.npz",
                               encode=lambda texts: [[1, 0] for _ in texts], model_id="test")
    memory.sync()
    archive.rebuild_date_index(dates)
    calls = []

    def hybrid(question, *, top_k):
        calls.append(question)
        return memory.search(question, top_k=top_k)

    config = dict(date_index=dates, hybrid_search=hybrid, reference_day="2025-04-01")
    view, _ = route_search(memory, "前天发生什么", time_field="event", **config)
    assert [row["text"] for row in json.loads(view)] == ["数据库迁移原因"]
    view, _ = route_search(memory, "前天聊了什么", time_field="observed", **config)
    assert [row["text"] for row in json.loads(view)] == ["数据库检查"]
    assert calls == []
    for question in ("前面怎么说的", "上一次什么时候", "三月份说过什么"):
        route_search(memory, question, time_field="observed", **config)
    route_search(memory, "前天那个事情", **config)
    assert len(calls) == 4


def test_explicit_date_axis_filters_base_and_delta(tmp_path):
    archive = LocalArchive(tmp_path / "archive.db", project="demo")
    dates = tmp_path / "dates.db"
    archive.write(source="host", conversation="chat", message="old", text="数据库迁移",
                  observed_at="2025-11-21T09:00:00+08:00", event_time="2025-03")
    updated = IncrementalVectorMemory(archive, tmp_path / "vectors.npz",
                                      encode=lambda texts: [[1, 0] for _ in texts], model_id="test")
    updated.sync()
    archive.rebuild_date_index(dates)
    archive.write(source="live", conversation="chat", message="delta", text="导入任务",
                  observed_at="2025-03-29", event_time="2025-10")
    updated.sync()
    with pytest.raises(ValueError, match="revision"):
        updated.search("迁移", date_index=dates, time_field="event", period="2025-03")
    archive.rebuild_date_index(dates)
    for field, period in (("observed", "2025-11-21"), ("event", ["2025-03-30", "2025-04-01"])):
        view, refs = updated.search("迁移", date_index=dates, time_field=field, period=period)
        hit, = json.loads(view)
        assert updated.read_source(hit["source_ref"], source_refs=refs)["text"] == "数据库迁移"
        assert hit["time"]["event_time"] == {"start": "2025-03-01", "end": "2025-03-31"}
    view, _ = updated.search("迁移", date_index=dates, time_field="observed", period="2025-03")
    assert [hit["text"] for hit in json.loads(view)] == ["导入任务"]
    assert updated.search("迁移", date_index=dates, time_field="event", period="2025-04")[0] == "[]"
    boost = dict(date_index=dates, time_field="event", time_mode="boost")
    view, _ = updated.search("迁移", period="2025-10", **boost)
    assert [hit["text"] for hit in json.loads(view)] == ["导入任务", "数据库迁移"]
    fallback, _ = updated.search("迁移", period="2025-04", **boost)
    baseline, _ = updated.search("迁移")
    assert [hit["text"] for hit in json.loads(fallback)] == [hit["text"] for hit in json.loads(baseline)]
    with pytest.raises(ValueError, match="provide date_index"):
        updated.search("迁移", time_mode="boost")


def test_archive_search_sync_and_readback_across_processes(tmp_path):
    user_dir = tmp_path / "中文路径"
    user_dir.mkdir()
    history = user_dir / "chat.json"
    original = "SQLite 反复遇到数据库锁，最终团队决定迁移。"
    history.write_text(json.dumps({"conversation": "迁移", "messages": [
        {"id": "one", "text": original, "period": "2025-03"},
        {"id": "two", "text": "PostgreSQL 评审过备份策略。"},
    ]}, ensure_ascii=False), encoding="utf-8")
    db, index = user_dir / "archive.db", user_dir / "vectors.npz"
    archive = LocalArchive(db, project="demo")
    assert archive.import_file(history) == 2
    calls = []

    def encode(texts):
        calls.extend(texts)
        return [[1, 0] if "SQLite" in text else [0, 1] for text in texts]

    local = LocalVectorMemory(archive, index, encode=encode, model_id="test-encoder")
    assert local.sync() == 2
    assert local.sync() == 0
    archive.write(source="live", conversation="迁移", message="one", text="备份演练通过。")
    with pytest.raises(ValueError, match="stale"):
        local.search("SQLite 为什么迁移？")
    assert local.sync() == 1
    assert calls == [original, "PostgreSQL 评审过备份策略。", "备份演练通过。"]
    with pytest.raises(ValueError, match="project or model"):
        LocalVectorMemory(archive, index, encode=encode, model_id="different")
    code = """
import json, sys
from stampmem.archive import LocalArchive
from stampmem.local_vector import LocalVectorMemory
db, index = sys.argv[1:]
memory = LocalVectorMemory(LocalArchive(db, project="demo"), index, model_id="test-encoder",
                           encode=lambda texts: [[1,0] if "SQLite" in s else [0,1] for s in texts])
assert memory.sync() == 0
view, refs = memory.search("SQLite 为什么迁移？", top_k=1, excerpt_chars=10)
hit = json.loads(view)[0]
assert memory.read_source(hit["source_ref"], source_refs={}) is None
print(json.dumps([hit, memory.read_source(hit["source_ref"], source_refs=refs)]))
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    proc = subprocess.run([sys.executable, "-c", code, str(db), str(index)],
                          capture_output=True, text=True, check=True, env=env)
    preview, full = json.loads(proc.stdout)
    assert preview["text"] == original[:10] + "…"
    assert full["text"] == original
    assert full["time"]["ts_period_start"] == "2025-03-01"
    assert full["time"]["ts_period_end"] == "2025-03-31"


def test_incremental_updates_survive_reopen_and_compaction(tmp_path):
    archive = LocalArchive(tmp_path / "archive.db", project="demo")
    index = tmp_path / "vectors.npz"
    vectors = {"old": [1, 0], "unchanged": [0, 1], "first revision": [1, 1],
               "second revision": [1, 2], "new": [1, 0]}
    calls = []

    def encode(texts):
        calls.extend(texts)
        return [vectors[text] for text in texts]

    def write(key, body):
        return archive.write(source="host", conversation="chat", message=key, text=body)

    def open_memory():
        return IncrementalVectorMemory(archive, index, encode=encode, model_id="test")

    old = write("a", "old")
    write("b", "unchanged")
    memory = open_memory()
    assert memory.sync() == 2
    base = index.read_bytes()
    write("a", "first revision")
    assert memory.sync() == 1
    write("a", "second revision")
    write("c", "new")
    assert memory.sync() == 2
    assert index.read_bytes() == base
    reopened = open_memory()
    assert reopened.sync() == 0
    before, _ = reopened.search("old", top_k=3)
    expected = ["new", "second revision", "unchanged"]
    assert [hit["text"] for hit in json.loads(before)] == expected
    code = """
import json, sys
from stampmem.archive import LocalArchive
from stampmem.local_vector import IncrementalVectorMemory
archive = LocalArchive(sys.argv[1], project="demo")
memory = IncrementalVectorMemory(archive, sys.argv[2], model_id="test",
                                 encode=lambda texts: [[1,0] for _ in texts])
view, _ = memory.search("old", top_k=3)
print(json.dumps([hit["text"] for hit in json.loads(view)]))
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    proc = subprocess.run([sys.executable, "-c", code, str(archive.path), str(index)],
                          capture_output=True, text=True, check=True, env=env)
    assert json.loads(proc.stdout) == expected
    assert archive.read(old)["text"] == "old"
    calls.clear()
    reopened.compact()
    assert not calls
    after, _ = open_memory().search("old", top_k=3)
    assert [hit["text"] for hit in json.loads(after)] == expected
    assert index.read_bytes() != base
