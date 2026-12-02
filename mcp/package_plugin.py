"""Assemble the local ChatGPT plugin bundle around the frozen binary."""

from __future__ import annotations

import json
import platform
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"

_PLUGIN_JSON = {
    "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
    "name": "elrikpiro",
    "version": "0.1.0",
    "description": "Read your ElrikPiro tasks.",
}


def _executable() -> Path:
    name = "elrikpiro-mcp.exe" if sys.platform == "win32" else "elrikpiro-mcp"
    path = DIST / name
    if not path.is_file():
        raise SystemExit(f"missing frozen binary: {path} (run build.py first)")
    return path


def _mcp_json(executable_name: str) -> dict:
    return {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
        "mcpServers": {
            "elrikpiro": {
                "type": "stdio",
                "command": "${PLUGIN_ROOT}/bin/" + executable_name,
                "cwd": "${PLUGIN_ROOT}",
            }
        }
    }


def main() -> int:
    binary = _executable()
    tag = f"{sys.platform}-{platform.machine()}"
    archive = DIST / f"elrikpiro-chatgpt-{tag}.zip"

    DIST.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(
            "plugin.json", json.dumps(_PLUGIN_JSON, indent=2) + "\n"
        )
        bundle.writestr(
            "mcp.json", json.dumps(_mcp_json(binary.name), indent=2) + "\n"
        )
        bundle.write(binary, f"bin/{binary.name}")

    print(f"wrote {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
