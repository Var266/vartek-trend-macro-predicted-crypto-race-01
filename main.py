#!/usr/bin/env python3
"""Sandbox entrypoint for the make.fun predicted-crypto-race-01 entry.

The actual trading for this race happens outside this sandbox: a live bot
(bot.py, running on the operator's own machine) trades a paper account on
predicted.gg during the race window and keeps its results in a receipt
file, PREDICTED.json. This sandbox has no network access and no
credentials, so it cannot trade, poll prices, or verify anything live.

What this entrypoint does instead is deliberately tiny: it copies the
receipt file produced by the live bot into the sandbox output directory,
unchanged, byte for byte. The graders can then read the receipt -- which
identifies the predicted.gg agent and the binding order placed for this
competition -- and score the account's equity curve from the venue's own
records.

Source lookup, in order:
  1. $MAKEFUN_BOT_DIR/PREDICTED.json   (default directory: /bot)
  2. PREDICTED.json next to this file  (fallback, e.g. a plain checkout)

Destination:
  $MAKEFUN_OUTPUT_DIR/PREDICTED.json   (default directory: /output)

Exit status is 0 when the copy succeeds and 1 (with a message on stderr)
when the receipt is missing or cannot be copied.
"""

import os
import shutil
import sys

RECEIPT_NAME = "PREDICTED.json"
DEFAULT_BOT_DIR = "/bot"
DEFAULT_OUTPUT_DIR = "/output"


def find_receipt(bot_dir):
    """Return the path of the receipt to copy, or None if there is none."""
    primary = os.path.join(bot_dir, RECEIPT_NAME)
    if os.path.isfile(primary):
        return primary
    beside_this_file = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), RECEIPT_NAME
    )
    if os.path.isfile(beside_this_file):
        return beside_this_file
    return None


def main():
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR", DEFAULT_BOT_DIR)
    output_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", DEFAULT_OUTPUT_DIR)

    source = find_receipt(bot_dir)
    if source is None:
        print(
            "error: %s not found in %s or next to main.py"
            % (RECEIPT_NAME, bot_dir),
            file=sys.stderr,
        )
        return 1

    destination = os.path.join(output_dir, RECEIPT_NAME)
    try:
        os.makedirs(output_dir, exist_ok=True)
        # copyfile moves the bytes verbatim: no newline translation, no
        # reformatting, so the receipt the graders read is exactly the
        # receipt the live bot produced.
        shutil.copyfile(source, destination)
    except OSError as exc:
        # Name both paths: in the sandbox log this is usually the only
        # clue whether the bot mount or the output mount is at fault.
        print(
            "error: could not copy %s to %s: %s" % (source, destination, exc),
            file=sys.stderr,
        )
        return 1

    print("copied %s -> %s" % (source, destination))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
