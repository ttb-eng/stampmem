"""Regression tests for transactional memory and its actual MCP transport."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from stampmem.mcp_server import LocalMemoryTools
from stampmem.mcp_store import MemoryErrorDetail, MemoryStore


def entry(message_id="m1", **overrides):
    return {"source_system": "test", "conversation_id": "c1", "message_id": message_id,
            "text": "SQLite 数据库迁移到方案 B。", "observed_time": "2026-12-03T00:15:00+08:00",
            "event_times": ["2026-11-24"], "source_label": "演示记录", **overrides}


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "memory.db", "project", "Asia/Shanghai")


def period(axis, start, until, **mode):
    return {"axis": axis, "from": start, "until": until, **mode}


def test_exact_time_axes_and_unknown_times(store):
    store.write_batch([entry(), entry("unknown", observed_time=None, event_times=[]),
                       entry("month", observed_time="2026-11", event_times=["2026-11"])])
    hits, _ = store.search(query="SQLite数据库")
    assert len(hits) == 3
    observed = period("observed", "2026-12-03", "2026-12-04")
    hits, retrieval = store.search(query="迁移", time=observed)
    assert [row[2] for row in hits] == ["contained"]
    assert hits[0][1]["time"]["observed_time"]["start_utc"] == "2026-12-02T16:15:00.000000Z"
    assert retrieval["applied_time"]["timezone"] == "Asia/Shanghai"
    event = period("event", "2026-11-24", "2026-11-25")
    hits, _ = store.search(time=event)
    assert [row[2] for row in hits] == ["overlap", "contained"]
    assert store.search(time=period("event", "2026-12-03", "2026-12-04"))[0] == []
    hits, _ = store.search(query="迁移", time={**event, "mode": "boost"})
    assert [row[2] for row in hits] == ["overlap", "contained", None]
    with pytest.raises(MemoryErrorDetail, match="exclusive end"):
        store.search(time=period("event", "2026-11-25", "2026-11-25"))


def test_calendar_and_session_context_use_observation_time(store, tmp_path):
    tools = LocalMemoryTools(store)
    clock = "2026-12-04T00:15:00+08:00"
    assert tools.session_context("empty", clock)["last_observed_at"] is None
    store.write_batch([
        entry("latest"),
        entry("future", observed_time="2026-12-06"),
        entry("month", observed_time="2026-11"),
        entry("range", observed_time=["2026-11-23", "2026-11-24"]),
        entry("unknown", observed_time=None),
    ])
    context = tools.session_context("resume", clock, limit=1)
    assert context["last_observed_at"]["original_value"] == "2026-12-03T00:15:00+08:00"
    source = tools.read_source(context["hits"][0]["source_ref"])
    assert source["time"]["observed_at"] == context["last_observed_at"]
    export = tmp_path / "calendar"
    assert store.export_calendar(export) == {"messages": 5}
    assert {path.relative_to(export).as_posix() for path in export.rglob("*.jsonl")} == {
        "2026/12/03/messages.jsonl", "2026/12/06/messages.jsonl", "2026/11/unknown-day.jsonl",
        "date-ranges/messages.jsonl", "undated/messages.jsonl",
    }
    with pytest.raises(FileExistsError):
        store.export_calendar(export)


def test_same_revision_retry_and_concurrent_writes(store):
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(store.write, [entry()] * 12))
    assert sum(row["status"] == "created" for row in results) == 1
    assert len({row["recorded_at"] for row in results}) == 1
    canonical = entry()
    canonical["observed_at"] = canonical.pop("observed_time")
    assert store.write(canonical)["status"] == "duplicate"
    with pytest.raises(MemoryErrorDetail, match="Conflicting observed_at"):
        store.write({**canonical, "observed_time": "2026-12-04"})
    with pytest.raises(MemoryErrorDetail) as conflict:
        store.write(entry(text="changed at the same revision"))
    assert conflict.value.code == "VERSION_CONFLICT"
    assert store.write(entry(source_revision=3, text="修改后的原文"))["status"] == "revised"
    assert store.write(entry())["status"] == "duplicate"
    with pytest.raises(MemoryErrorDetail, match="conflicts"):
        store.write(entry(source_revision=2))
    assert store.search(query="SQLite")[0] == []
    assert len(store.search(query="修改")[0]) == 1


def test_transaction_failure_rolls_back_indexes_and_archive(store):
    with store.connection(write=True) as db:
        db.execute("CREATE TRIGGER fail_on_spans BEFORE INSERT ON spans BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        store.write(entry())
    assert store.search(query="数据库")[0] == []
    with store.connection(write=True) as db:
        assert db.execute("SELECT count(*) FROM versions").fetchone() == (0,)
        db.execute("DROP TRIGGER fail_on_spans")
    assert store.write(entry())["status"] == "created"


def test_source_scope_paging_expiry_and_delete_replay(store):
    stored = entry(text="前半段和后半段")
    store.write(stored)
    with pytest.raises(MemoryErrorDetail, match="configured scope"):
        MemoryStore(store.path, "different", "Asia/Shanghai")
    current_time = [1]
    tools = LocalMemoryTools(store, clock=lambda: current_time[0])
    ref = tools.search_memory("r1", query="前半段")["hits"][0]["source_ref"]
    assert tools.read_source(ref, length=3)["text"] == "前半段"
    assert tools.read_source(ref, offset=3)["text"] == "和后半段"
    with pytest.raises(MemoryErrorDetail, match="unavailable"):
        LocalMemoryTools(store).read_source(ref)
    current_time[0] += 300
    with pytest.raises(MemoryErrorDetail, match="unavailable"):
        tools.read_source(ref)
    ref = tools.search_memory("r2", query="前半段")["hits"][0]["source_ref"]
    store.write({**stored, "source_revision": 2, "text": "更新过的前半段"})
    with pytest.raises(MemoryErrorDetail, match="unavailable"):
        tools.read_source(ref)
    ref = tools.search_memory("r3", query="前半段")["hits"][0]["source_ref"]
    assert store.delete("test", "c1", "m1")
    with pytest.raises(MemoryErrorDetail, match="unavailable"):
        tools.read_source(ref)
    assert store.search(query="前半段")[0] == []
    with pytest.raises(MemoryErrorDetail, match="deleted"):
        store.write({**stored, "source_revision": 3})


def test_output_budget_and_non_valid_database(tmp_path, store):
    records = [entry(str(i), text="迁移" * 200, event_times=["2026-11-24"] * 16) for i in range(20)]
    store.write_batch(records)
    result = LocalMemoryTools(store).search_memory("r1", query="迁移", limit=20)
    assert 0 < len(result["hits"]) < 20 and result["truncated"]
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf8")) <= 16 * 1024
    foreign = tmp_path / "legacy.db"
    with sqlite3.connect(foreign) as db:
        db.execute("CREATE TABLE legacy (body TEXT)")
    with pytest.raises(MemoryErrorDetail, match="new database"):
        MemoryStore(foreign, "project", "Asia/Shanghai")


def test_backup_restore_and_abrupt_writer_exit(tmp_path, store):
    store.write(entry())
    backup = tmp_path / "backup.db"
    store.backup(backup)
    with pytest.raises(FileExistsError):
        store.backup(backup)
    with subprocess.Popen(
        [sys.executable, "-c", """
import sqlite3, sys, time
db = sqlite3.connect(sys.argv[1])
db.execute('BEGIN IMMEDIATE')
db.execute('DELETE FROM keywords')
db.execute('DELETE FROM spans')
print('transaction open', flush=True)
time.sleep(30)
""", str(store.path)], stdout=subprocess.PIPE, text=True
    ) as process:
        try:
            assert process.stdout.readline().strip() == "transaction open"
        finally:
            process.kill()
            process.wait(timeout=10)
    restored = MemoryStore(backup, "project", "Asia/Shanghai")
    for memory in (store, restored):
        assert memory.check() == {"ok": True, "current_messages": 1}
        assert memory.search(query="迁移")[0][0][1]["text"] == entry()["text"]


def test_wal_reader_snapshot_does_not_block_writer(tmp_path):
    driver = pytest.importorskip("pysqlite3")
    memory = MemoryStore(tmp_path / "wal.db", "project", "Asia/Shanghai", journal="wal", driver=driver)
    memory.write(entry())
    with memory.connection() as reader, ThreadPoolExecutor(max_workers=1) as executor:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM heads").fetchone() == (1,)
        result = executor.submit(memory.write, entry("new")).result(timeout=5)
        assert result["status"] == "created"
        assert reader.execute("SELECT count(*) FROM heads").fetchone() == (1,)
    assert memory.check() == {"ok": True, "current_messages": 2}


def test_mcp_stdio_across_process_restart(tmp_path):
    pytest.importorskip("mcp")
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.shared.exceptions import McpError

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    reference = "a" * 32
    (inbox / f"{reference}.json").write_text(json.dumps(entry(), ensure_ascii=False), encoding="utf-8")
    database = tmp_path / "memory.db"
    command = [sys.executable, "-m", "stampmem.mcp_server", "--db", str(database),
               "--project", "project", "--timezone", "Asia/Shanghai"]
    repo = Path(__file__).resolve().parents[1]
    missing = subprocess.run([*command, "serve"], cwd=repo, capture_output=True)
    assert missing.returncode == 1
    assert b"Project database not found" in missing.stderr
    assert not database.exists()
    assert subprocess.run([*command, "init"], cwd=repo, capture_output=True, check=True).returncode == 0
    base = [*command[1:], "serve"]

    async def validate():
        with (tmp_path / "service.log").open("w", encoding="utf-8") as logs:
            writer = StdioServerParameters(command=sys.executable, args=[*base, "--inbox", str(inbox)], cwd=repo)
            async with stdio_client(writer, errlog=logs) as streams, ClientSession(*streams) as session:
                initialized = await session.initialize()
                assert initialized.instructions is None
                assert initialized.capabilities.prompts is None
                assert {tool.name for tool in (await session.list_tools()).tools} == {
                    "remember", "search_memory", "session_context", "read_source"
                }
                denied = await session.call_tool("remember", {"message_ref": "../private"})
                assert denied.isError and denied.structuredContent is None
                assert json.loads(denied.content[0].text)["code"] == "WRITE_NOT_AUTHORIZED"
                for status in ("created", "duplicate"):
                    result = await session.call_tool("remember", {"message_ref": reference})
                    assert not result.isError and result.structuredContent["status"] == status
                result = await session.call_tool("search_memory", {"query": "迁移"})
                previous = result.structuredContent["hits"][0]["source_ref"]

            reader = StdioServerParameters(command=sys.executable, args=base, cwd=repo)
            async with stdio_client(reader, errlog=logs) as streams, ClientSession(*streams) as session:
                await session.initialize()
                assert {tool.name for tool in (await session.list_tools()).tools} == {
                    "search_memory", "session_context", "read_source"
                }
                with pytest.raises(McpError, match="Unknown stampmem tool"):
                    await session.call_tool("remember", {"message_ref": reference})
                invalid = await session.call_tool("search_memory", {"query": "迁移", "db": "private"})
                assert invalid.isError and invalid.structuredContent is None
                assert json.loads(invalid.content[0].text)["code"] == "INVALID_ARGUMENT"
                expired = await session.call_tool("read_source", {"source_ref": previous})
                assert expired.isError and expired.structuredContent is None
                assert json.loads(expired.content[0].text)["code"] == "SOURCE_UNAVAILABLE"
                same_day = await session.call_tool("search_memory", {
                    "query": "迁移", "time": period("observed", "2026-12-03", "2026-12-03")})
                assert same_day.isError and same_day.structuredContent is None
                error = json.loads(same_day.content[0].text)
                assert error["code"] == "INVALID_ARGUMENT" and "exclusive end" in error["message"]
                for when in (period("observed", "2026-12-03", "2026-12-04"),
                             period("event", "2026-11-24", "2026-11-25")):
                    result = await session.call_tool("search_memory", {"query": "迁移", "time": when})
                    assert not result.isError
                    hit, = result.structuredContent["hits"]
                    full = await session.call_tool("read_source", {"source_ref": hit["source_ref"]})
                    assert not full.isError and full.structuredContent["text"] == entry()["text"]
    anyio.run(validate)
    logs = (tmp_path / "service.log").read_text(encoding="utf-8")
    assert "WRITE_NOT_AUTHORIZED" in logs and entry()["text"] not in logs
