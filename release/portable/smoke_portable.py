"""Exercise the standalone wheel over stdio in its own virtual environment."""

from importlib.metadata import version
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check(root):
    inbox = root / "inbox"
    inbox.mkdir()
    reference = "a" * 32
    expected = "11 月 24 日切换到方案 B，因为 A 未通过高峰压测。"
    entry = {
        "source_system": "smoke",
        "conversation_id": "chat-1",
        "message_id": "message-1",
        "text": expected,
        "observed_at": "2026-12-03T09:00:00+08:00",
        "event_times": ["2026-11-24"],
    }
    (inbox / f"{reference}.json").write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
    db_path = root / "memory.sqlite3"
    base = ["-m", "stampmem_mcp.mcp_server", "--db", str(db_path),
            "--project", "smoke", "--timezone", "Asia/Shanghai"]
    missing = subprocess.run([sys.executable, *base, "serve"], capture_output=True)
    assert missing.returncode == 1 and b"Project database not found" in missing.stderr
    assert not db_path.exists()
    subprocess.run([sys.executable, *base, "init"], capture_output=True, check=True)
    save = StdioServerParameters(command=sys.executable, args=[*base, "serve", "--inbox", str(inbox)])
    search = StdioServerParameters(command=sys.executable, args=[*base, "serve"])
    with (root / "server.log").open("w", encoding="utf-8") as log:
        async with stdio_client(save, errlog=log) as streams, ClientSession(*streams) as session:
            info = await session.initialize()
            assert info.serverInfo.version == version("stampmem"), info.serverInfo.version
            assert info.instructions is None and info.capabilities.prompts is None
            assert {item.name for item in (await session.list_tools()).tools} == {
                "remember", "search_memory", "read_source"
            }
            written = await session.call_tool("remember", {"message_ref": reference})
            assert not written.isError and written.structuredContent["status"] == "created"

        async with stdio_client(search, errlog=log) as streams, ClientSession(*streams) as session:
            await session.initialize()
            assert {item.name for item in (await session.list_tools()).tools} == {
                "search_memory", "read_source"
            }
            for axis, start, end in (("event", "2026-11-24", "2026-11-25"),
                                     ("observed", "2026-12-03", "2026-12-04")):
                result = await session.call_tool("search_memory", {
                    "query": "方案", "time": {"axis": axis, "from": start, "until": end},
                })
                assert not result.isError
                hit, = result.structuredContent["hits"]
                assert hit["time"]["observed_at"]["original_value"] == "2026-12-03T09:00:00+08:00"
                source = await session.call_tool("read_source", {"source_ref": hit["source_ref"]})
                assert not source.isError and source.structuredContent["text"] == expected
                assert source.structuredContent["time"]["observed_at"] == hit["time"]["observed_at"]
    backup = root / "backup.sqlite3"
    subprocess.run([sys.executable, *base, "backup", str(backup)], capture_output=True, check=True)
    restored = subprocess.run(
        [sys.executable, "-m", "stampmem_mcp.mcp_server", "--db", str(backup),
         "--project", "smoke", "--timezone", "Asia/Shanghai", "check"], capture_output=True, check=True,
    )
    assert json.loads(restored.stdout) == {"ok": True, "current_messages": 1}


if __name__ == "__main__":
    assert all(find_spec(package) is None for package in (
        "stampmem", "chromadb", "numpy", "sentence_transformers", "torch"
    )), "Run in a clean environment with only the standalone MCP installed."
    with TemporaryDirectory(prefix="stampmem_portable_smoke_") as path:
        anyio.run(check, Path(path))
    print("Passed: version, missing-database guard, tool contract, writes, restart search, and backup.")
