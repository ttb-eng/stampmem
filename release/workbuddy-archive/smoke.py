"""Exercise incremental watching, scope filtering, retry and restart in an isolated database."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys


with TemporaryDirectory(prefix="stampmem-workbuddy-test-") as temp:
    root = Path(temp)
    logs, workspace = root / "logs", root / "workspace"
    logs.mkdir()
    workspace.mkdir()
    db = root / "db.sqlite3"
    state = root / "progress.json"
    cli = [sys.executable, "-m", "stampmem_mcp.mcp_server", "--db", str(db),
           "--project", "smoke", "--timezone", "Asia/Shanghai"]
    watch = [sys.executable, str(Path(__file__).with_name("watch.py")), "--logs", str(logs),
             "--workspace", str(workspace), "--db", str(db), "--project", "smoke",
             "--state", str(state), "--once"]

    def invoke(args, expected=0):
        result = subprocess.run(args, capture_output=True)
        assert result.returncode == expected, result.stderr
        return result.stdout

    def count(expected):
        assert json.loads(invoke([*cli, "check"]))["current_messages"] == expected

    def record(identity, session="one", cwd=workspace, role="user"):
        return {"type": "message", "role": role, "id": identity, "sessionId": session,
                "timestamp": 1797048000000, "cwd": str(cwd), "content": [
                    {"type": "input_text", "text": f"<system-reminder>INTERNAL</system-reminder>\n<user_query>{identity}</user_query>"}]}

    def append(path, event):
        with path.open("ab") as stream:
            stream.write(json.dumps(event).encode("utf-8") + b"\n")

    invoke([*cli, "init"])
    first = logs / "first.jsonl"
    append(first, record("old"))
    invoke(watch)
    count(0)
    append(first, record("new"))
    append(first, record("foreign", cwd=root))
    append(first, record("assistant", role="assistant"))
    part = json.dumps(record("partial")).encode()
    with first.open("ab") as stream:
        stream.write(part[:30])
    invoke(watch)
    count(1)
    with first.open("ab") as stream:
        stream.write(part[30:] + b"\n")
    append(logs / "second.jsonl", record("new", session="two"))
    invoke(watch)
    count(3)
    invoke(watch)
    count(3)
    append(first, record("retry"))
    # A temporarily mismatched project causes a write failure without advancing the checkpoint.
    before = state.read_bytes()
    saved = db.with_suffix(".offline")
    db.rename(saved)
    db.touch()
    try:
        invoke(watch, expected=1)
        assert state.read_bytes() == before
    finally:
        db.unlink()
        saved.rename(db)
    invoke(watch)
    count(4)
    dest = root / "calendar"
    invoke([*cli, "export-calendar", str(dest)])
    messages = [json.loads(line) for file in dest.rglob("*.jsonl")
                for line in file.read_text(encoding="utf-8").splitlines()]
    assert {m["text"] for m in messages} == {"new", "partial", "retry"}
    assert all("INTERNAL" not in m["text"] for m in messages)
    reply = record("assistant-visible", role="assistant")
    reply["content"] = [{"type": "output_text", "text": "Assistant response"}]
    append(first, reply)
    second_progress = root / "historical-progress.json"
    historical = [*watch]
    historical[historical.index("--state") + 1] = str(second_progress)
    historical.extend(["--include-assistant"])
    invoke([*historical, "--import-existing"])
    count(6)
    invoke(historical)
    count(6)
    final = root / "final"
    invoke([*cli, "export-calendar", str(final)])
    final_records = [json.loads(line) for file in final.rglob("*.jsonl")
                     for line in file.read_text(encoding="utf-8").splitlines()]
    assert {m["role"] for m in final_records} == {"user", "assistant"}
    assert sum(m["role"] == "assistant" for m in final_records) == 1
    print("PASS: fresh-only, project scope, partial line, new session, restart, retry and exact user query.")
    print("PASS: historical import and incremental replay use one identity and preserve roles.")
