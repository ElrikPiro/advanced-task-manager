"""Entry point for the local task adapter in source mode."""

import sys
from pathlib import Path

from elrikpiro_mcp.server import main


def _config_path() -> Path:
    if getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"):
        return Path(sys.executable).resolve().with_name("env.yml")
    return Path(__file__).resolve().with_name("env.yml")


if __name__ == "__main__":
    main(_config_path())
