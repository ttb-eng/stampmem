"""Local stdio MCP adapter and operator commands for stampmem."""

import argparse
from collections import OrderedDict
from datetime import timedelta
from importlib import import_module
from importlib.resources import files
import json
from pathlib import Path
import re
import sqlite3
import sys
from threading import Lock
from time import monotonic
from uuid import uuid4

from . import __version__
from .mcp_store import MemoryErrorDetail, MemoryStore, encode_json


_ENVELOPE_BYTES = 256 * 1024
_SEARCH_BYTES = 16 * 1024
_INBOX_REF = re.compile(r"[0-9a-f]{32}")
_LOG_LOCK = Lock()


def _log(**fields):
    with _LOG_LOCK:
        print(encode_json(fields), file=sys.stderr, flush=True)


def _sqlite_error(exc):
    primary = (getattr(exc, "sqlite_errorcode", 0) or 0) & 255
    # Older DB-API implementations omit the SQLite extended error code.
    detail = str(exc) if not primary else ""
    if primary in (5, 6) or detail in {"database is locked", "database table is locked", "database is busy"}:
        return MemoryErrorDetail("STORAGE_BUSY", "Storage is busy. Retry the operation.", retryable=True)
    if primary == 9 or detail == "interrupted":
        return MemoryErrorDetail("DEADLINE_EXCEEDED", "The search exceeded its storage budget.", retryable=True)
    return MemoryErrorDetail("STORAGE_ERROR", "SQLite could not complete the operation.")


def _standalone_schema(schema, definitions):
    reachable = {}

    def visit(value):
        if isinstance(value, dict):
            reference = value.get("$ref", "")
            if reference.startswith("#/$defs/"):
                name = reference.removeprefix("#/$defs/")
                if name not in reachable:
                    reachable[name] = definitions[name]
                    visit(definitions[name])
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(schema)
    return {**schema, "$defs": reachable} if reachable else schema


def _public_times(stored_times):
    return {"observed_at": stored_times["observed_time"], "event_times": stored_times["event_times"]}


class LocalMemoryTools:
    def __init__(self, store, *, inbox=None, clock=monotonic):
        self.store = store
        self.inbox = Path(inbox).resolve(strict=True) if inbox else None
        if self.inbox and not self.inbox.is_dir():
            raise MemoryErrorDetail("INVALID_ARGUMENT", "The authorized inbox must be a directory.")
        self.clock = clock
        self.references = OrderedDict()
        self.lock = Lock()

    def remember(self, message_ref):
        missing = MemoryErrorDetail("WRITE_NOT_AUTHORIZED", "The host did not authorize this message reference.")
        if self.inbox is None or not _INBOX_REF.fullmatch(message_ref):
            raise missing
        try:
            path = (self.inbox / f"{message_ref}.json").resolve(strict=True)
            if path.parent != self.inbox or not path.is_file():
                raise missing
            with path.open("rb") as stream:
                data = stream.read(_ENVELOPE_BYTES + 1)
            if len(data) > _ENVELOPE_BYTES:
                raise missing
            entry = json.loads(data)
        except (OSError, ValueError, RecursionError) as exc:
            raise missing from exc
        return self.store.write(entry)

    def _prune(self, now, max_searches=128):
        while self.references and (
            len(self.references) > max_searches or next(iter(self.references.values()))[0] <= now
        ):
            self.references.popitem(last=False)

    def search_memory(self, request_id, *, relative_time=None, **arguments):
        if relative_time is not None:
            if "time" in arguments:
                raise MemoryErrorDetail("INVALID_ARGUMENT", "Supply only one time filter.")
            day = self.store.project_time(relative_time["current_time"]).date()
            try:
                day -= timedelta(days=relative_time["days_ago"])
                until = day + timedelta(days=1)
            except OverflowError as exc:
                raise MemoryErrorDetail("INVALID_ARGUMENT", "Relative date is outside the calendar.") from exc
            arguments["time"] = {"axis": relative_time["axis"], "from": day.isoformat(),
                                 "until": until.isoformat()}
        hits, retrieval = self.store.search(**arguments)
        result = {"request_id": request_id, "hits": [], "retrieval": retrieval,
                  "index_state": "disabled", "truncated": False}
        return self._attach_hits(result, hits)

    def session_context(self, request_id, current_time, limit=5):
        now, hits = self.store.recent(current_time, limit)
        latest = hits[0][1]["time"]["observed_time"] if hits else None
        result = {"request_id": request_id, "project": self.store.project,
                  "timezone": self.store.zone.key, "current_time": now.isoformat(),
                  "last_observed_at": latest, "hits": [], "truncated": False}
        return self._attach_hits(result, hits)

    def _attach_hits(self, result, hits):
        found = {}
        for record_id, entry, match in hits:
            source_ref = uuid4().hex
            text = entry["text"]
            result["hits"].append({
                "text": text if len(text) <= 320 else text[:319] + "…",
                "source_label": entry["source_label"],
                "time": _public_times(entry["time"]),
                "time_match": match, "source_ref": source_ref,
            })
            if len(encode_json(result).encode("utf-8")) > _SEARCH_BYTES:
                result["hits"].pop()
                result["truncated"] = True
                break
            found[source_ref] = record_id
        if found:
            with self.lock:
                now = self.clock()
                self.references[result["request_id"]] = (now + 300, found)
                self._prune(now)
        return result

    def read_source(self, source_ref, offset=0, length=4096):
        with self.lock:
            self._prune(self.clock())
            record_id = next((refs[source_ref] for _, refs in self.references.values()
                              if source_ref in refs), None)
        record = self.store.read_current(record_id) if record_id is not None else None
        if record is None:
            raise MemoryErrorDetail("SOURCE_UNAVAILABLE", "The source is unavailable. Search again.")
        text = record["text"]
        if offset > len(text):
            raise MemoryErrorDetail("INVALID_ARGUMENT", "The source offset is beyond the original text.")
        end = offset + length
        return {"text": text[offset:end], "source_label": record["source_label"],
                "time": _public_times(record["time"]), "next_offset": end if end < len(text) else None}


def create_server(service):
    from anyio import CapacityLimiter, to_thread
    from jsonschema import Draft202012Validator
    from mcp import types
    from mcp.server import Server
    from mcp.shared.exceptions import McpError

    contract = json.loads(files(__package__).joinpath("mcp_contract.json").read_text(encoding="utf-8"))
    tools = {}
    validators = {}
    for item in contract["tools"]:
        if item["name"] == "remember" and service.inbox is None:
            continue
        for key in ("inputSchema", "outputSchema"):
            item[key] = _standalone_schema(item[key], contract["$defs"])
        tools[item["name"]] = types.Tool.model_validate(item)
        validators[item["name"]] = tuple(Draft202012Validator(
            item[key], format_checker=Draft202012Validator.FORMAT_CHECKER
        ) for key in ("inputSchema", "outputSchema"))
    server = Server("stampmem", version=__version__)
    read_slots = CapacityLimiter(8)
    write_slot = CapacityLimiter(1)

    @server.list_tools()
    async def list_tools():
        return list(tools.values())

    def execute(name, arguments, queued_at):
        request_id = uuid4().hex
        start = monotonic()
        queue_ms = round((start - queued_at) * 1000, 3)
        input_validator, output_validator = validators[name]
        try:
            if not input_validator.is_valid(arguments):
                raise MemoryErrorDetail("INVALID_ARGUMENT", "Arguments do not conform to the tool schema.")
            if name in {"search_memory", "session_context"}:
                result = getattr(service, name)(request_id, **arguments)
            else:
                result = {"request_id": request_id, **getattr(service, name)(**arguments)}
            if not output_validator.is_valid(result):
                raise MemoryErrorDetail("STORAGE_ERROR", "The service produced an invalid result.")
            output = encode_json(result)
            _log(tool=name, request_id=request_id, outcome="ok",
                 queue_ms=queue_ms, elapsed_ms=round((monotonic() - start) * 1000, 3),
                 bytes=len(output.encode("utf-8")),
                 hits=len(result.get("hits", ())), status=result.get("status"),
                 axis=((arguments.get("time") or {}).get("axis")))
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=output)], structuredContent=result
            )
        except service.store.sqlite.Error as exc:
            error = _sqlite_error(exc)
        except MemoryErrorDetail as exc:
            error = exc
        except Exception:
            error = MemoryErrorDetail("STORAGE_ERROR", "The operation could not be completed.")
        _log(tool=name, request_id=request_id, outcome=error.code,
             queue_ms=queue_ms, elapsed_ms=round((monotonic() - start) * 1000, 3))
        result = {"request_id": request_id, "code": error.code,
                  "message": str(error), "retryable": error.retryable}
        # The advertised outputSchema describes successful results only.
        # Some clients validate structuredContent even on isError=True.
        # Keep the machine-readable error in text without an incompatible
        # structuredContent object, so the actual error reaches the agent.
        return types.CallToolResult(
            isError=True, content=[types.TextContent(type="text", text=encode_json(result))],
        )

    async def call_tool(request):
        name = request.params.name
        if name not in tools:
            raise McpError(types.ErrorData(code=types.INVALID_PARAMS, message="Unknown stampmem tool."))
        slots = write_slot if name == "remember" else read_slots
        result = await to_thread.run_sync(execute, name, request.params.arguments or {}, monotonic(), limiter=slots)
        return types.ServerResult(result)

    # The SDK decorator wraps unknown tools as execution errors. Register the handler
    # directly to preserve the protocol error and report validated business errors separately.
    server.request_handlers[types.CallToolRequest] = call_tool

    return server


def import_jsonl(store, path):
    counts = {"created": 0, "revised": 0, "duplicate": 0}
    pending = []
    line_number = 0
    with Path(path).open("rb") as stream:
        while line := stream.readline(_ENVELOPE_BYTES + 1):
            line_number += 1
            try:
                if len(line) > _ENVELOPE_BYTES:
                    raise ValueError
                if line.strip():
                    pending.append(json.loads(line))
                if len(pending) >= 64:
                    for result in store.write_batch(pending):
                        counts[result["status"]] += 1
                    pending.clear()
            except MemoryErrorDetail as exc:
                raise MemoryErrorDetail(exc.code, f"Import stopped in the batch ending at line {line_number}.",
                                        retryable=exc.retryable) from exc
            except (ValueError, RecursionError) as exc:
                raise MemoryErrorDetail("INVALID_ARGUMENT", f"Import stopped in the batch ending at line {line_number}.") from exc
    try:
        for result in store.write_batch(pending):
            counts[result["status"]] += 1
    except MemoryErrorDetail as exc:
        raise MemoryErrorDetail(exc.code, f"Import stopped in the final batch ending at line {line_number}.",
                                retryable=exc.retryable) from exc
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(prog="stampmem-mcp", description=__doc__)
    parser.add_argument("--version", action="version", version=f"stampmem {__version__}")
    parser.add_argument("--db", required=True, help="Path to a stampmem MCP SQLite database")
    parser.add_argument("--project", required=True)
    parser.add_argument("--timezone", default="UTC")
    parser.add_argument("--journal", choices=("delete", "wal"), default="delete")
    parser.add_argument("--sqlite-driver", choices=("builtin", "pysqlite3"), default="builtin")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Initialize a project database")
    serve = commands.add_parser("serve", help="Serve the configured project over stdio")
    serve.add_argument("--inbox", help="Trusted host directory with authorized message envelopes")
    ingest = commands.add_parser("import", help="Import explicitly selected UTF-8 JSONL")
    ingest.add_argument("file")
    commands.add_parser("archive-message", help="Archive one host-authorized UTF-8 JSON message from stdin")
    commands.add_parser("check", help="Check SQLite and keyword index consistency")
    backup = commands.add_parser("backup", help="Write a consistent backup at a new local path")
    backup.add_argument("destination")
    export = commands.add_parser("export-calendar", help="Export current records to a new date-organized directory")
    export.add_argument("destination")
    delete = commands.add_parser("delete", help="Delete a message and block replay of that identity")
    delete.add_argument("source_system")
    delete.add_argument("conversation_id")
    delete.add_argument("message_id")
    args = parser.parse_args(argv)
    driver = sqlite3
    try:
        if args.sqlite_driver == "pysqlite3":
            try:
                driver = import_module("pysqlite3")
            except ImportError as exc:
                raise MemoryErrorDetail("INVALID_ARGUMENT", "Install pysqlite3 or select the built-in SQLite driver.") from exc
        store = MemoryStore(args.db, args.project, args.timezone, journal=args.journal, driver=driver,
                            create=args.command in {"init", "import"})
        if args.command == "init":
            print(encode_json({"initialized": True}))
        elif args.command == "import":
            print(encode_json(import_jsonl(store, args.file)))
        elif args.command == "archive-message":
            raw = sys.stdin.buffer.read(_ENVELOPE_BYTES + 1)
            try:
                if len(raw) > _ENVELOPE_BYTES:
                    raise ValueError
                entry = json.loads(raw.decode("utf-8"))
            except (ValueError, RecursionError) as exc:
                raise MemoryErrorDetail("INVALID_ARGUMENT", "Expected one UTF-8 JSON message within 256 KiB.") from exc
            print(encode_json(store.write(entry)))
        elif args.command == "check":
            result = store.check()
            print(encode_json(result))
            return 0 if result["ok"] else 1
        elif args.command == "backup":
            store.backup(args.destination)
            print(encode_json({"backup": "created"}))
        elif args.command == "export-calendar":
            print(encode_json(store.export_calendar(args.destination)))
        elif args.command == "delete":
            print(encode_json({"deleted": store.delete(args.source_system, args.conversation_id, args.message_id)}))
        else:
            import anyio
            from mcp.server.stdio import stdio_server

            server = create_server(LocalMemoryTools(store, inbox=args.inbox))

            async def run():
                async with stdio_server() as (reader, writer):
                    await server.run(reader, writer, server.create_initialization_options())

            anyio.run(run)
    except (OSError, driver.Error, MemoryErrorDetail, ImportError) as exc:
        if isinstance(exc, driver.Error):
            exc = _sqlite_error(exc)
        message = str(exc) if isinstance(exc, MemoryErrorDetail) else (
            "Install the stampmem MCP runtime dependencies." if isinstance(exc, ImportError) else "Local file operation failed."
        )
        code = exc.code if isinstance(exc, MemoryErrorDetail) else (
            "DEPENDENCY_MISSING" if isinstance(exc, ImportError) else "LOCAL_IO_ERROR")
        _log(outcome="startup_or_operator_error", code=code,
             retryable=isinstance(exc, MemoryErrorDetail) and exc.retryable, message=message)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
