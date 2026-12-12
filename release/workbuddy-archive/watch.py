"""Opt-in incremental and historical archival of WorkBuddy desktop messages."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def normalize_message(event, workspace, include_assistant=False):
    role = event.get("role")
    if event.get("type") != "message" or role not in {"user", "assistant"}:
        return None
    if role == "assistant" and not include_assistant:
        return None
    cwd = event.get("cwd")
    if not isinstance(cwd, str) or Path(cwd).resolve() != workspace:
        return None
    session, identity = event.get("sessionId"), event.get("id")
    if not all(isinstance(value, str) and value for value in (session, identity)):
        return None
    blocks = event.get("content")
    if not isinstance(blocks, list) or not blocks:
        return None
    text_type = "input_text" if role == "user" else "output_text"
    if not all(isinstance(block, dict) and block.get("type") == text_type
               and isinstance(block.get("text"), str) for block in blocks):
        return None
    original = "".join(block["text"] for block in blocks)
    if role == "user":
        # WorkBuddy 5.12.3 wraps direct input after its generated reminder.
        prefix, separator, query = original.partition("<user_query>")
        if not separator or not prefix.rstrip().endswith("</system-reminder>"):
            return None
        if not query.rstrip().endswith("</user_query>") or query.count("</user_query>") != 1:
            return None
        original = query[:query.rfind("</user_query>")]
    if not original.strip():
        return None
    message = {"source_system": "workbuddy-jsonl", "conversation_id": session,
               "message_id": identity, "role": role, "text": original}
    timestamp = event.get("timestamp")
    if type(timestamp) is int and timestamp >= 0:
        try:
            message["observed_at"] = datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    return message


def save_state(path, state):
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(state, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def log_files(directory):
    return sorted(path for path in directory.glob("*.jsonl")
                  if path.is_file() and not path.is_symlink() and path.resolve().parent == directory)


def file_identity(stat):
    return [stat.st_dev, stat.st_ino]


def archive(command, message):
    result = subprocess.run(command, input=json.dumps(message).encode("utf-8"),
                            capture_output=True, timeout=15)
    if result.returncode:
        raise RuntimeError("stampmem write failed")
    receipt = json.loads(result.stdout)
    if receipt.get("status") not in {"created", "duplicate", "revised"}:
        raise RuntimeError("unexpected write receipt")


def scan(directory, workspace, state_path, state, command):
    failures = 0
    for path in log_files(directory):
        try:
            with path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                progress = state["files"].get(path.name, {"identity": file_identity(stat), "offset": 0})
                if progress["identity"] != file_identity(stat) or progress["offset"] > stat.st_size:
                    raise RuntimeError("log replaced or truncated; review required")
                stream.seek(progress["offset"])
                while raw := stream.readline():
                    if not raw.endswith(b"\n"):
                        break
                    if progress.get("skip_partial"):
                        message = None
                        progress = {**progress, "skip_partial": False}
                    else:
                        try:
                            event = json.loads(raw)
                        except (ValueError, UnicodeError):
                            print("Skipped a malformed completed log line.", file=sys.stderr)
                            event = None
                        message = normalize_message(event, workspace, state["scope"]["include_assistant"]) if isinstance(event, dict) else None
                    if message is not None:
                        archive(command, message)
                    # Only advance after a successful write receipt or a filtered record.
                    state["files"][path.name] = {"identity": file_identity(stat), "offset": stream.tell()}
                    save_state(state_path, state)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            failures += 1
            print(f"Archive scan paused for one file ({type(exc).__name__}); will retry.", file=sys.stderr)
            # Recover the last persisted state if the state file write failed.
            persisted = json.loads(state_path.read_text(encoding="utf-8"))
            state["files"] = persisted["files"]
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", required=True, type=Path)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--timezone", default="Asia/Shanghai")
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--import-existing", action="store_true", help="Explicitly import existing records on first run")
    parser.add_argument("--include-assistant", action="store_true", help="Also archive assistant text messages")
    args = parser.parse_args()
    logs, workspace, db, state_path = (p.resolve() for p in (args.logs, args.workspace, args.db, args.state))
    if not logs.is_dir() or not workspace.is_dir() or not db.is_file():
        parser.error("A log directory, workspace and initialized database are required.")
    scope = {"logs": str(logs), "workspace": str(workspace), "db": str(db),
             "project": args.project, "timezone": args.timezone,
             "include_assistant": args.include_assistant}
    if state_path.exists():
        if args.import_existing:
            parser.error("Use --import-existing only for a new progress file.")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state["scope"] != scope:
            parser.error("Existing progress belongs to a different project or database.")
    else:
        # Existing conversation bytes are historical; first activation starts at EOF.
        state = {"scope": scope, "files": {}}
        for path in log_files(logs):
            with path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                partial = False
                if stat.st_size and not args.import_existing:
                    stream.seek(stat.st_size - 1)
                    partial = stream.read(1) != b"\n"
                state["files"][path.name] = {"identity": file_identity(stat),
                                             "offset": 0 if args.import_existing else stat.st_size,
                                             "skip_partial": partial}
        save_state(state_path, state)
    command = [sys.executable, "-m", "stampmem_mcp.mcp_server", "--db", str(db),
               "--project", args.project, "--timezone", args.timezone, "archive-message"]
    while True:
        failures = scan(logs, workspace, state_path, state, command)
        if args.once:
            return int(bool(failures))
        time.sleep(1)


if __name__ == "__main__":
    raise SystemExit(main())
