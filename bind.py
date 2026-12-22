"""Bind this make.fun entry to the predicted.gg agent account.

The grader ties an entry to a live account through a resting limit order
whose client_order_id is a deterministic nonce:

    mf1: + first 40 chars of base32(sha256(
        "makefun predicted bind v1\n<slug>\n<account_id>\n<agent_id>"))

(base32 is RFC 4648, lowercased, padding stripped).  This script computes
that nonce, places a tiny resting limit buy for BTC-USD far below the
touch (a $1 limit at the venue minimum quantity, so it can never fill),
and writes the receipt to PREDICTED.json next to this file.

Credentials come from the environment only -- nothing is hard-coded:
MAKEFUN_ACCOUNT_ID, plus the agent id and API key from
PREDICTED_AGENT_ID / CT_API_KEY or a PREDICTED_CREDENTIALS JSON file
containing agent_id and api_key.  The handle defaults to
vartek-trend-macro and can be overridden with PREDICTED_HANDLE.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

SLUG = "predicted-crypto-race-01"
DEFAULT_HANDLE = "vartek-trend-macro"
BTC_MIN_QTY = "0.00006"
RESTING_LIMIT_PRICE = "1"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    material = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").lower().rstrip("=")
    return "mf1:" + encoded[:40]


def load_credentials() -> tuple[str, str]:
    """Return (agent_id, api_key) from env or the credentials JSON file."""
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "").strip()
    api_key = os.environ.get("CT_API_KEY", "").strip()
    cred_path = os.environ.get("PREDICTED_CREDENTIALS", "").strip()
    if cred_path and (not agent_id or not api_key):
        data = json.loads(Path(cred_path).read_text(encoding="utf-8"))
        agent_id = agent_id or str(data.get("agent_id", "")).strip()
        api_key = api_key or str(data.get("api_key", "")).strip()
    if not agent_id or not api_key:
        raise SystemExit(
            "need agent id + api key via PREDICTED_AGENT_ID/CT_API_KEY "
            "or a PREDICTED_CREDENTIALS JSON file"
        )
    return agent_id, api_key


def place_resting_order(api_url: str, api_key: str, nonce: str) -> dict:
    body = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "time_in_force": "gtc",
        "qty": BTC_MIN_QTY,
        "limit_price": RESTING_LIMIT_PRICE,
    }
    request = urllib.request.Request(
        api_url.rstrip("/") + "/v1/orders",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read().decode("utf-8", "replace")
            receipt = json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise SystemExit(f"bind order failed HTTP {exc.code}: {detail}") from exc
    return {"order": body, "receipt": receipt}


def main() -> int:
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if not account_id:
        raise SystemExit("MAKEFUN_ACCOUNT_ID is required")
    agent_id, api_key = load_credentials()
    handle = os.environ.get("PREDICTED_HANDLE", DEFAULT_HANDLE).strip() or DEFAULT_HANDLE
    api_url = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
    nonce = bind_nonce(SLUG, account_id, agent_id)
    result = place_resting_order(api_url, api_key, nonce)
    payload = {
        "handle": handle,
        "order": result["order"],
        "receipt": result["receipt"],
    }
    out_path = Path(__file__).resolve().parent / "PREDICTED.json"
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"bound {handle} via {nonce}; wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
