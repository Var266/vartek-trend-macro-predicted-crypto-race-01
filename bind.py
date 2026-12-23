#!/usr/bin/env python3
"""Bind-by-receipt helper for the make.fun predicted-crypto-race-01 entry.

The race is scored from a live paper-trading account on predicted.gg, so
the entry has to prove, in a way the graders can check from the venue's
own records, which predicted.gg agent belongs to this make.fun entry.
That proof is a single resting order whose client_order_id is a nonce
derived deterministically from the competition slug, the make.fun account
id, and the predicted.gg agent id:

    nonce = "mf1:" + first 40 chars of base32(sha256(
        "makefun predicted bind v1\n<slug>\n<account_id>\n<agent_id>"))

using RFC 4648 base32, lowercased, with padding stripped. Anyone who
knows the three ids can recompute the nonce and look the order up on the
venue; nobody can fake it for an account they do not control, because
placing the order requires that account's API key.

The order itself is intentionally inert: a limit buy of the venue's
minimum quantity of BTC-USD (0.00006) at a price of $1, far below any
plausible market price, good-till-cancelled. It is expected to rest on
the book unfilled for the whole race and never affect the equity curve.

Credentials come only from the environment, never from this file:

  CT_API_KEY              predicted.gg API key (Bearer token), or
  PREDICTED_CREDENTIALS   path to a JSON file with api_key / agent_id /
                          handle fields
  MAKEFUN_ACCOUNT_ID      make.fun account id (required)
  PREDICTED_AGENT_ID      predicted.gg agent id (or from credentials)
  PREDICTED_AGENT_HANDLE  predicted.gg handle (or from credentials)

Optional overrides: COMPETITION_SLUG (default predicted-crypto-race-01)
and PREDICTED_API_URL (default https://api.predicted.gg).

On success the venue's order response is written to PREDICTED.json in the
repository root as {"handle": ..., "order": ..., "receipt": ...}, which
is the receipt main.py later copies into the sandbox output. On any
missing input or API failure the script prints the problem to stderr and
exits nonzero without writing a receipt.
"""

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_SLUG = "predicted-crypto-race-01"
DEFAULT_API_URL = "https://api.predicted.gg"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) vartek-trend-macro/1.0"

# The binding order: minimum venue quantity at a price that will not fill.
BIND_SYMBOL = "BTC-USD"
BIND_LIMIT_PRICE = "1"
BIND_QTY = "0.00006"


def make_nonce(slug, account_id, agent_id):
    """Derive the mf1: binding nonce from the three public identifiers."""
    material = "makefun predicted bind v1\n%s\n%s\n%s" % (
        slug,
        account_id,
        agent_id,
    )
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def load_credentials():
    """Collect credentials and identifiers from the environment.

    Returns a dict with api_key, account_id, agent_id and handle; any of
    them may be None if not supplied. Explicit environment variables win
    over values from the credentials file.
    """
    from_file = {}
    credentials_path = os.environ.get("PREDICTED_CREDENTIALS")
    if credentials_path:
        with open(credentials_path, "r", encoding="utf-8") as handle:
            from_file = json.load(handle)
        if not isinstance(from_file, dict):
            # A list/string here means the wrong file was pointed at;
            # fail loudly instead of treating every field as missing.
            raise ValueError(
                "credentials file %s does not contain a JSON object"
                % credentials_path
            )

    return {
        "api_key": os.environ.get("CT_API_KEY") or from_file.get("api_key"),
        "account_id": os.environ.get("MAKEFUN_ACCOUNT_ID"),
        "agent_id": os.environ.get("PREDICTED_AGENT_ID")
        or from_file.get("agent_id"),
        "handle": os.environ.get("PREDICTED_AGENT_HANDLE")
        or from_file.get("handle"),
    }


def place_bind_order(api_url, api_key, nonce):
    """POST the resting $1 limit buy and return the parsed JSON response."""
    payload = {
        "symbol": BIND_SYMBOL,
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "time_in_force": "gtc",
        "limit_price": BIND_LIMIT_PRICE,
        "qty": BIND_QTY,
        "client_order_id": nonce,
    }
    request = urllib.request.Request(
        api_url.rstrip("/") + "/v1/orders",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(request) as response:
        return json.loads(response.read().decode("utf-8"))


def main():
    slug = os.environ.get("COMPETITION_SLUG", DEFAULT_SLUG)
    api_url = os.environ.get("PREDICTED_API_URL", DEFAULT_API_URL)

    try:
        credentials = load_credentials()
    except (OSError, ValueError) as exc:
        print("error: could not load credentials: %s" % exc, file=sys.stderr)
        return 1

    missing = [
        name
        for name, value in (
            ("CT_API_KEY or PREDICTED_CREDENTIALS", credentials["api_key"]),
            ("MAKEFUN_ACCOUNT_ID", credentials["account_id"]),
            ("PREDICTED_AGENT_ID", credentials["agent_id"]),
            ("PREDICTED_AGENT_HANDLE", credentials["handle"]),
        )
        if not value
    ]
    if missing:
        print(
            "error: missing required environment: %s" % ", ".join(missing),
            file=sys.stderr,
        )
        return 1

    nonce = make_nonce(
        slug, credentials["account_id"], credentials["agent_id"]
    )

    try:
        order = place_bind_order(api_url, credentials["api_key"], nonce)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        print(
            "error: order placement failed: HTTP %s %s" % (exc.code, body),
            file=sys.stderr,
        )
        return 1
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print("error: order placement failed: %s" % exc, file=sys.stderr)
        return 1

    receipt = {
        "handle": credentials["handle"],
        "order": order,
        "receipt": {
            "slug": slug,
            "account_id": credentials["account_id"],
            "agent_id": credentials["agent_id"],
            "nonce": nonce,
        },
    }
    receipt_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json"
    )
    try:
        with open(receipt_path, "w", encoding="utf-8") as handle:
            json.dump(receipt, handle, indent=2)
            handle.write("\n")
    except OSError as exc:
        print("error: could not write receipt: %s" % exc, file=sys.stderr)
        return 1

    print("bind order placed, receipt written to %s" % receipt_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
