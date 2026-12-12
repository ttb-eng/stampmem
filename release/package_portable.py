"""Build the standalone stampmem MCP release from explicitly selected sources."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from shutil import copy2
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = Path(__file__).with_name("portable")
RUNTIME_FILES = ("_period.py", "mcp_server.py", "mcp_store.py", "mcp_contract.json", "mcp_deploy.py")


def archive(path, inputs):
    with ZipFile(path, "x", ZIP_DEFLATED) as bundle:
        for member, source in inputs.items():
            bundle.write(source, member)
    with ZipFile(path) as bundle:
        if bundle.testzip() is not None or set(bundle.namelist()) != inputs.keys():
            raise ValueError(f"Archive validation failed for {path.name}")
        if any(bundle.read(member) != source.read_bytes() for member, source in inputs.items()):
            raise ValueError(f"Archive content changed in {path.name}")


def build(output, version):
    with TemporaryDirectory(prefix="stampmem_portable_") as temp:
        stage = Path(temp) / "project"
        runtime = stage / "stampmem_mcp"
        runtime.mkdir(parents=True)
        for name in RUNTIME_FILES:
            copy2(ROOT / "stampmem" / name, runtime / name)
        (runtime / "__init__.py").write_text(f"__version__ = {version!r}\n", encoding="utf-8")
        copy2(TEMPLATES / "pyproject.toml", stage)
        wheel_name = f"stampmem-{version}-py3-none-any.whl"
        guide = (TEMPLATES / "INTEGRATION.md").read_text(encoding="utf-8")
        guide = guide.replace("@MCP_WHEEL@", wheel_name).replace("@VERSION@", version)
        (stage / "INTEGRATION.md").write_text(guide, encoding="utf-8")
        copy2(ROOT / "LICENSE", stage)
        built = Path(temp) / "artifacts"
        built.mkdir()
        run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
             "--wheel-dir", str(built), str(stage)], check=True)
        wheel = built / wheel_name
        with ZipFile(wheel) as release:
            if release.testzip() is not None or not {
                f"stampmem_mcp/{name}" for name in RUNTIME_FILES
            } <= set(release.namelist()):
                raise ValueError("MCP wheel is missing runtime files.")
        release = built / f"stampmem-{version}.zip"
        wheel_manifest = built / "wheel-sha256.json"
        wheel_manifest.write_text(json.dumps({"file": wheel.name, "sha256": sha256(wheel.read_bytes()).hexdigest()}),
                                  encoding="utf-8")
        archive(release, {
            wheel.name: wheel,
            "INTEGRATION.md": stage / "INTEGRATION.md",
            "mcp.example.json": TEMPLATES / "mcp.example.json",
            "mcp_contract.json": ROOT / "stampmem" / "mcp_contract.json",
            "LICENSE": ROOT / "LICENSE",
            "install.py": TEMPLATES / "install.py",
            "wheel-sha256.json": wheel_manifest,
            "adapters/workbuddy/watch.py": TEMPLATES.parent / "workbuddy-archive" / "watch.py",
            "adapters/workbuddy/smoke.py": TEMPLATES.parent / "workbuddy-archive" / "smoke.py",
            "adapters/workbuddy/README.md": TEMPLATES.parent / "workbuddy-archive" / "README.md",
            "adapters/dsh/index.js": TEMPLATES.parent / "dsh-archive" / "index.js",
            "adapters/dsh/package.json": TEMPLATES.parent / "dsh-archive" / "package.json",
            "adapters/dsh/cordis.patch.yml": TEMPLATES.parent / "dsh-archive" / "cordis.patch.yml",
            "adapters/dsh/smoke.js": TEMPLATES.parent / "dsh-archive" / "smoke.js",
            "adapters/dsh/README.md": TEMPLATES.parent / "dsh-archive" / "README.md",
        })
        products = sorted((wheel, release))
        sums = built / "SHA256SUMS"
        sums.write_text("".join(f"{sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                                for path in products), encoding="ascii")
        output.mkdir(parents=True, exist_ok=False)
        for path in (*products, sums):
            copy2(path, output)


def main():
    with (TEMPLATES / "pyproject.toml").open("rb") as metadata:
        version = tomllib.load(metadata)["project"]["version"]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "portable" / version)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        parser.error(f"Output directory already exists: {output}")
    build(output, version)
    print(output)


if __name__ == "__main__":
    main()
