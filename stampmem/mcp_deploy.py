"""Generate and validate a local stampmem MCP connection."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys


def connection_args(db, project, timezone, inbox=None):
    args = ["-m", "stampmem_mcp.mcp_server", "--db", str(Path(db).resolve()),
            "--project", project, "--timezone", timezone, "serve"]
    if inbox is not None:
        args.extend(["--inbox", str(Path(inbox).resolve())])
    return args


def config_for(db, project, timezone, inbox=None):
    return {"mcpServers": {"stampmem": {
        "command": sys.executable, "args": connection_args(db, project, timezone, inbox),
    }}}


def load_config(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON configuration key.")
            result[key] = value
        return result
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def write_config(path, desired):
    if path.exists():
        if load_config(path) != desired:
            raise ValueError("Existing configuration differs; choose another output path.")
        return
    with path.open("x", encoding="utf-8") as stream:
        json.dump(desired, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


async def probe(args):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    with anyio.fail_after(20):
        async with stdio_client(StdioServerParameters(command=sys.executable, args=args)) as streams:
            async with ClientSession(*streams) as session:
                version = (await session.initialize()).serverInfo.version
                tools = sorted(tool.name for tool in (await session.list_tools()).tools)
                result = await session.call_tool("session_context", {
                    "current_time": datetime.now(timezone.utc).isoformat(), "limit": 1,
                })
                if result.isError:
                    raise RuntimeError("session_context failed")
                return version, tools


def doctor(args, config):
    expected = config["mcpServers"]["stampmem"]["args"]
    report = {"config_valid": False, "database_ok": False, "stdio_ok": False,
              "host_connection": "unverified", "automatic_archive": "unverified"}
    try:
        actual = load_config(args.config)["mcpServers"]["stampmem"]
        if Path(actual["command"]).resolve() != Path(sys.executable).resolve() or actual["args"] != expected:
            raise ValueError("Configuration differs from this project or Python environment.")
        report["config_valid"] = True
        check = [sys.executable, *connection_args(args.db, args.project, args.timezone)[:-1], "check"]
        completed = subprocess.run(check, capture_output=True, timeout=15)
        if completed.returncode:
            raise RuntimeError("Database check failed; verify the database, project and timezone.")
        report["database"] = json.loads(completed.stdout)
        report["database_ok"] = report["database"]["ok"]
        if not report["database_ok"]:
            raise RuntimeError("Database consistency check failed.")
        import anyio
        version, tools = anyio.run(probe, expected)
        report.update(version=version, tools=tools)
        required = {"search_memory", "session_context", "read_source"}
        if args.inbox is not None:
            required.add("remember")
        report["stdio_ok"] = set(tools) == required
        if not report["stdio_ok"]:
            raise RuntimeError("Unexpected tool list.")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        report["error"] = str(exc)
    except Exception as exc:
        report["error"] = f"Local stdio probe failed ({type(exc).__name__})."
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["stdio_ok"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("config", "doctor"))
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--timezone", default="Asia/Shanghai")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--inbox", type=Path)
    args = parser.parse_args()
    desired = config_for(args.db, args.project, args.timezone, args.inbox)
    if args.action == "config":
        write_config(args.config, desired)
        return 0
    return doctor(args, desired)


if __name__ == "__main__":
    raise SystemExit(main())
