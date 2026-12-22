"""Bind-by-receipt helper for predicted-crypto-race-01.

Computes the deterministic bind nonce

    mf1: + base32(sha256("makefun predicted bind v1\\n" + slug + "\\n"
                         + makefun_account_id + "\\n" + agent_id))[:40]

(lowercase, unpadded RFC 4648), places one far-below-touch resting
limit buy on BTC-USD carrying that nonce as client_order_id, and
writes PREDICTED.json ({handle, order, receipt}) at the repository
root.  The resting order is priced at $1 for BTC, so it never fills
and cannot pollute the race window; it exists only so the signed
receipt deterministically binds the predicted.gg agent to the
make.fun entry.

Environment (never commit keys):
  CT_API_KEY              predicted.gg agent API key, or
  PREDICTED_CREDENTIALS   JSON file with api_key / agent_id / handle
  MAKEFUN_ACCOUNT_ID      make.fun account id of the entrant
  PREDICTED_AGENT_ID      fresh predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  fresh predicted.gg agent handle
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) vartek-trend-macro/1.0"
SLUG = os.environ.get("COMPETITION_SLUG", "predicted-crypto-race-01")


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    encoded = base64.b32encode(hashlib.sha256(preimage).digest())
    return "mf1:" + encoded.decode().rstrip("=").lower()[:40]


def credentials() -> dict:
    cred = {}
    path = os.environ.get("PREDICTED_CREDENTIALS", "").strip()
    if path:
        with open(path) as fh:
            cred = json.load(fh)
    return {
        "api_key": os.environ.get("CT_API_KEY", "").strip() or cred.get("api_key", ""),
        "agent_id": os.environ.get("PREDICTED_AGENT_ID", "").strip() or cred.get("agent_id", ""),
        "handle": os.environ.get("PREDICTED_AGENT_HANDLE", "").strip() or cred.get("handle", ""),
        "account_id": os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip(),
    }


def main() -> int:
    cred = credentials()
    missing = [k for k, v in cred.items() if not v]
    if missing:
        print(f"missing credentials: {', '.join(missing)}", file=sys.stderr)
        return 1
    nonce = bind_nonce(SLUG, cred["account_id"], cred["agent_id"])
    order_request = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        API_BASE + "/v1/orders",
        data=json.dumps(order_request).encode(),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {cred['api_key']}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            accepted = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:400]}",
              file=sys.stderr)
        return 1
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print(f"unexpected response shape: {sorted(accepted)}", file=sys.stderr)
        return 1
    out = Path(__file__).resolve().parent / "PREDICTED.json"
    out.write_text(json.dumps(
        {"handle": cred["handle"], "order": order, "receipt": receipt}, indent=2) + "\n")
    print(f"bound @{cred['handle']} nonce={nonce} order_status={order.get('status')} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
