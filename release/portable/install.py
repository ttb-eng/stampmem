"""Install a verified local stampmem wheel into a dedicated project runtime."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, type=Path, help="Dedicated installation directory")
    parser.add_argument("--project", required=True)
    parser.add_argument("--timezone", default="Asia/Shanghai")
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--inbox", type=Path, help="Existing trusted host-owned inbox (optional)")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.error("Python 3.10 or later is required.")
    import sqlite3
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE VIRTUAL TABLE probe USING fts5(text)")
    bundled = Path(__file__).resolve().parent
    manifest = json.loads((bundled / "wheel-sha256.json").read_text(encoding="utf-8"))
    wheel = (args.wheel or bundled / manifest["file"]).resolve()
    if wheel.name != manifest["file"] or sha256(wheel.read_bytes()).hexdigest() != manifest["sha256"]:
        parser.error("Wheel hash mismatch; obtain the matching release from the official repository.")
    target = args.target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    venv = target / ".venv"
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.exists():
        run(sys.executable, "-m", "venv", venv)
    # pip uses normal TLS certificate verification and its existing trusted indexes.
    run(python, "-m", "pip", "install", wheel)
    run(python, "-m", "pip", "check")
    db = target / "memory.sqlite3"
    config = target / "mcp.json"
    base = ["--db", str(db), "--project", args.project, "--timezone", args.timezone]
    options = ["--inbox", str(args.inbox.resolve())] if args.inbox is not None else []
    if args.inbox is not None and not args.inbox.is_dir():
        parser.error("The authorized inbox must already exist.")
    run(python, "-m", "stampmem_mcp.mcp_server", *base, "init")
    run(python, "-m", "stampmem_mcp.mcp_deploy", "config", *base, "--config", config, *options)
    run(python, "-m", "stampmem_mcp.mcp_deploy", "doctor", *base, "--config", config, *options)
    print(json.dumps({"config": str(config), "database": str(db),
                      "host_connection": "requires host configuration and actual tool test"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
