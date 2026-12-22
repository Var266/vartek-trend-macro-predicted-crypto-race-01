"""Sandbox entrypoint for the predicted-crypto-race-01 make.fun entry.

The make.fun sandbox is network-isolated: it cannot reach predicted.gg,
Kraken, or any other live venue, so no trading happens here.  Live trading
runs outside the sandbox in ``bot.py`` against the predicted.gg API.

This entrypoint therefore has exactly one job: copy ``PREDICTED.json`` --
the bind receipt proving this entry is tied to the live bot's account --
from the bot directory (``MAKEFUN_BOT_DIR``, default ``/bot``) into the
output directory (``MAKEFUN_OUTPUT_DIR``, default ``/output``),
byte-for-byte, so the grader can read it.

If ``/bot/PREDICTED.json`` is absent, fall back to the copy sitting next
to this file (the committed one).  Exit 0 on success, 1 with a message on
stderr when no source file can be found or the copy fails.
"""

import os
import shutil
import sys
from pathlib import Path


def find_source() -> Path | None:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    candidate = bot_dir / "PREDICTED.json"
    if candidate.is_file():
        return candidate
    beside = Path(__file__).resolve().parent / "PREDICTED.json"
    if beside.is_file():
        return beside
    return None


def main() -> int:
    source = find_source()
    if source is None:
        print("PREDICTED.json not found in bot dir or beside main.py", file=sys.stderr)
        return 1
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    destination = output_dir / "PREDICTED.json"
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        # Guard against a truncated copy: the receipt must arrive intact.
        if destination.stat().st_size != source.stat().st_size:
            print("copied PREDICTED.json size mismatch", file=sys.stderr)
            return 1
    except OSError as exc:
        print(f"failed to copy PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    print(f"copied {source} -> {destination} ({destination.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
