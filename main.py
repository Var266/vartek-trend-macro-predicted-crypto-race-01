"""Sandbox entrypoint for predicted-crypto-race-01.

The make.fun grading sandbox is network-isolated and takes no
environment secrets.  Its only job is to copy the committed
PREDICTED.json bind receipt from the repository root (/bot) to
/output/PREDICTED.json, byte for byte, so the house can verify the
bind and read the bound agent's signed window snapshot from
predicted.gg.  Live trading happens outside the sandbox: see bot.py.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    src = bot_dir / "PREDICTED.json"
    if not src.is_file():
        # Local runs (repo root as cwd) fall back to the file beside us.
        src = Path(__file__).resolve().parent / "PREDICTED.json"
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(src, output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {src}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
