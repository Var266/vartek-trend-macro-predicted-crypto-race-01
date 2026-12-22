"""Vartek Trend Macro: live bot for predicted-crypto-race-01.

Runs on the entrant's own machine against https://api.predicted.gg
(paper spot crypto) throughout the 24-hour race window
2026-12-22T12:00Z .. 2026-12-23T12:00Z, scored by annualized
MPPM(gamma=10) over two equal 12-hour UTC splits.

Strategy in one paragraph: long-only diversified momentum over liquid
Kraken-listed spot pairs that predicted.gg also lists.  Each cycle the
bot scores every symbol by volatility-normalised 6h/24h/72h momentum
plus an EMA trend term, holds the top names with positive scores, and
scales gross exposure by market breadth.  Because gamma=10 punishes
variance between the two splits and a losing split far more than it
rewards a single big split, exposure is split-aware: a good first
split is protected with a low second-split cap, while a losing first
split raises the cap and concentrates into the strongest names, since
only a positive total clears the cash-par floor.  A drawdown guard
cuts exposure as equity falls from its peak, positions are flattened
into the deadline, and a fill-count safeguard guarantees the
>=10 window-fills gate with small tagged round trips if rebalancing
alone has not produced enough fills.

Every race order carries client_order_id "mf1.<commit8>.<n>" with a
monotonic counter persisted in the state file, so the >=80% tagged
share gate holds across restarts.  client_order_id is also the
venue's idempotency key, so a retried POST cannot double-fill.

Environment (never commit keys):
  CT_API_KEY            predicted.gg agent API key, or
  PREDICTED_CREDENTIALS path to a JSON file holding {"api_key": ...}
  RACE_COMMIT8          first 8 hex chars of the submitted commit SHA
  BOT_STATE             state file path (default ./bot-state.json)
  POLL_INTERVAL_SEC     seconds between cycles (default 1200)
  ONCE                  "1" runs one cycle and exits
  DRY_RUN               "1" prints intended orders without sending
"""

from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KRAKEN_BASE = "https://api.kraken.com/0/public"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) vartek-trend-macro/1.0"
ASSET_CLASS = "crypto"

WINDOW_START = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
SPLIT_AT = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
WINDOW_END = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
START_EQUITY = 100_000.0

# predicted.gg symbol -> (Kraken pair, venue min_qty)
UNIVERSE = {
    "BTC-USD": ("XBTUSD", 0.00006),
    "ETH-USD": ("ETHUSD", 0.002),
    "SOL-USD": ("SOLUSD", 0.05),
    "XRP-USD": ("XRPUSD", 4.0),
    "LINK-USD": ("LINKUSD", 0.35),
    "AVAX-USD": ("AVAXUSD", 0.5),
    "DOGE-USD": ("DOGEUSD", 50.0),
    "LTC-USD": ("LTCUSD", 0.08),
    "ADA-USD": ("ADAUSD", 20.0),
    "XLM-USD": ("XLMUSD", 25.0),
    "NEAR-USD": ("NEARUSD", 1.0),
    "SUI-USD": ("SUIUSD", 5.0),
    "UNI-USD": ("UNIUSD", 0.7),
    "AAVE-USD": ("AAVEUSD", 0.03),
    "TRX-USD": ("TRXUSD", 16.0),
}
# HYPE/ZEC are deliberately excluded: the venue caps each order at 10%
# of the symbol's last-minute traded volume, and their minute volume
# makes the cap a few dollars -- untradeable at portfolio scale.

MAX_NAME_FRAC = 0.30          # per-symbol cap, fraction of equity
REBALANCE_MIN_USD = 700.0     # ignore deltas smaller than this ...
REBALANCE_MIN_FRAC = 0.008    # ... or this fraction of equity
MIN_ORDER_USD = 400.0
TARGET_FILLS = 14             # gate is 10; keep a margin
ORDER_SLICE_USD = 2200.0      # venue caps orders at 10% of 1-min volume


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, *, method: str = "GET", payload=None, api_key: str = "",
              timeout: int = 45):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


class Bot:
    def __init__(self) -> None:
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        cred_path = os.environ.get("PREDICTED_CREDENTIALS", "").strip()
        if not self.api_key and cred_path:
            with open(cred_path) as fh:
                self.api_key = json.load(fh)["api_key"]
        if not self.api_key:
            raise RuntimeError("CT_API_KEY or PREDICTED_CREDENTIALS is required")
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if len(self.commit8) != 8 or any(c not in "0123456789abcdef" for c in self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
        self.state_path = os.environ.get("BOT_STATE", "bot-state.json")
        self.dry_run = os.environ.get("DRY_RUN", "") == "1"
        self.state = self._load_state()

    # -- state ---------------------------------------------------------
    def _load_state(self) -> dict:
        try:
            with open(self.state_path) as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            state = {}
        state.setdefault("seq", 0)
        state.setdefault("peak_equity", START_EQUITY)
        state.setdefault("split1_equity", None)
        state.setdefault("orders_sent", 0)
        return state

    def _save_state(self) -> None:
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.state, fh)
        os.replace(tmp, self.state_path)

    # -- venue ---------------------------------------------------------
    def api(self, path: str, payload=None):
        method = "GET" if payload is None else "POST"
        last_exc = None
        for attempt in range(3):
            try:
                return http_json(API_BASE + path, method=method, payload=payload,
                                 api_key=self.api_key)
            except urllib.error.HTTPError as exc:
                body = exc.read().decode(errors="replace")[:300]
                raise RuntimeError(f"HTTP {exc.code} {path}: {body}") from exc
            except Exception as exc:  # network blip; POST retry is idempotent
                last_exc = exc
                time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"{path} failed after retries: {last_exc}")

    def account(self) -> float:
        return float(self.api("/v1/account")["equity"])

    def positions(self) -> dict:
        out = {}
        for item in self.api("/v1/positions").get("items", []):
            qty = float(item["qty"])
            mark = item.get("mark_price")
            out[item["symbol"]] = {
                "qty": qty,
                "qty_str": str(item["qty"]),
                "value": qty * float(mark) if mark is not None
                         else float(item.get("cost_basis") or 0.0),
            }
        return out

    def fill_count(self) -> int:
        try:
            page = self.api("/v1/fills?limit=500")
            return len(page.get("items", []))
        except Exception as exc:
            log(f"fill count unavailable ({exc}); using orders_sent")
            return int(self.state.get("orders_sent", 0))

    def place(self, symbol: str, side: str, *, notional=None, qty=None,
              _cap_retry: int = 0) -> bool:
        self.state["seq"] += 1
        client_id = f"mf1.{self.commit8}.{self.state['seq']}"
        order = {
            "client_order_id": client_id,
            "symbol": symbol,
            "asset_class": ASSET_CLASS,
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if notional is not None:
            order["notional"] = f"{notional:.2f}"
        if qty is not None:
            order["qty"] = qty
        self._save_state()  # persist seq before sending: never reuse an id
        if self.dry_run:
            log(f"DRY {side} {symbol} {order.get('notional') or order.get('qty')} id={client_id}")
            return True
        try:
            accepted = self.api("/v1/orders", payload=order)
        except RuntimeError as exc:
            log(f"order rejected {side} {symbol} id={client_id}: {exc}")
            # Volume cap: the venue names the largest quantity it would
            # take right now.  Retry once at 85% of that cap (as a qty
            # order) when the cap is still a meaningful size.
            import re as _re
            match = _re.search(r'"max_qty"\s*:\s*"([0-9.]+)"', str(exc))
            if match and "volume_cap" in str(exc) and _cap_retry < 2:
                cap_qty = float(match.group(1)) * 0.85
                min_qty = UNIVERSE.get(symbol, ("", 0.0))[1]
                if cap_qty >= min_qty and cap_qty > 0:
                    log(f"volume_cap retry {side} {symbol} qty={cap_qty:.8f}")
                    time.sleep(2)
                    return self.place(symbol, side,
                                      qty=f"{cap_qty:.8f}".rstrip("0").rstrip("."),
                                      _cap_retry=_cap_retry + 1)
            return False
        self.state["orders_sent"] += 1
        self._save_state()
        info = accepted.get("order", {})
        log(f"{side} {symbol} notional={order.get('notional')} qty={order.get('qty')} "
            f"id={client_id} status={info.get('status')} "
            f"filled_qty={info.get('filled_qty')} avg_px={info.get('avg_fill_price')} "
            f"fees={info.get('fees')}")
        return True

    # -- market data / signals -----------------------------------------
    def kraken_closes(self, pair: str) -> list:
        doc = http_json(f"{KRAKEN_BASE}/OHLC?pair={pair}&interval=60")
        result = doc.get("result") or {}
        for key, candles in result.items():
            if key != "last":
                return [float(c[4]) for c in candles]
        raise RuntimeError(f"no Kraken candles for {pair}: {doc.get('error')}")

    @staticmethod
    def ema(values: list, span: int) -> float:
        k = 2.0 / (span + 1)
        out = values[0]
        for v in values[1:]:
            out = v * k + out * (1 - k)
        return out

    def signals(self) -> dict:
        out = {}
        for symbol, (pair, _min_qty) in UNIVERSE.items():
            try:
                closes = self.kraken_closes(pair)
            except Exception as exc:
                log(f"signal skip {symbol}: {exc}")
                continue
            if len(closes) < 80:
                continue
            px = closes[-1]

            def ret(hours: int) -> float:
                return px / closes[-1 - hours] - 1.0

            hourly = [math.log(closes[i] / closes[i - 1])
                      for i in range(len(closes) - 72, len(closes))]
            vol24 = max(statistics.pstdev(hourly) * math.sqrt(24), 0.008)
            trend = self.ema(closes[-96:], 12) / self.ema(closes[-96:], 48) - 1.0
            momentum = 0.45 * ret(6) + 0.35 * ret(24) + 0.20 * ret(72)
            score = momentum / vol24 + 0.5 * trend / vol24
            out[symbol] = {"px": px, "r6": ret(6), "r24": ret(24),
                           "r72": ret(72), "vol24": vol24, "score": score}
            time.sleep(0.4)  # stay polite with the public feed
        return out

    # -- sizing ----------------------------------------------------------
    def gross_target(self, sig: dict, equity: float, now: datetime) -> tuple:
        """Return (gross_fraction, max_names) for this cycle."""
        # Breadth on the tradable horizon: after a multi-day selloff every
        # absolute score can be negative while the tape is bouncing, so
        # gross keys off 6h breadth, with score breadth as a confirm.
        breadth = (sum(1 for s in sig.values() if s["r6"] > 0)
                   / max(len(sig), 1))
        score_breadth = (sum(1 for s in sig.values() if s["score"] > 0)
                         / max(len(sig), 1))
        btc = sig.get("BTC-USD", {"r6": 0.0, "vol24": 0.03})
        if breadth >= 0.70 and btc["r6"] > 0 and score_breadth >= 0.30:
            gross = 0.78
        elif breadth >= 0.60 and btc["r6"] > 0:
            gross = 0.55
        elif breadth >= 0.40:
            gross = 0.38
        elif breadth >= 0.25:
            gross = 0.25
        else:
            gross = 0.15
        if btc["vol24"] > 0.04:
            gross *= 0.7
        max_names = 6

        if now >= SPLIT_AT:
            split1_equity = self.state.get("split1_equity") or equity
            r1 = split1_equity / START_EQUITY - 1.0
            r2_so_far = equity / split1_equity - 1.0 if split1_equity else 0.0
            if r1 >= 0.008:
                gross = min(gross, 0.28)      # protect a good first split
                max_names = 5
            elif r1 >= 0.0:
                gross = min(gross, 0.55)
                max_names = 5
            elif r1 >= -0.015:
                gross = max(gross, 0.75)      # recovery: par needs a gain
                max_names = 4
            else:
                gross = max(gross, 0.92)
                max_names = 3
            if r2_so_far >= 0.010 and now >= SPLIT_AT + timedelta(hours=6):
                gross = min(gross, 0.30)      # lock in a strong second split
            log(f"split2 r1={r1 * 100:+.3f}% r2_so_far={r2_so_far * 100:+.3f}%")

        peak = max(float(self.state.get("peak_equity", equity)), equity)
        self.state["peak_equity"] = peak
        drawdown = 1.0 - equity / peak if peak > 0 else 0.0
        if drawdown >= 0.030:
            gross *= 0.30
        elif drawdown >= 0.018:
            gross *= 0.55
        elif drawdown >= 0.010:
            gross *= 0.80
        log(f"breadth={breadth:.2f} btc_r6={btc['r6'] * 100:+.2f}% "
            f"btc_vol24={btc['vol24'] * 100:.2f}% dd={drawdown * 100:.2f}% "
            f"gross={gross:.2f} max_names={max_names} scores="
            + ",".join(f"{s}:{v['score']:+.2f}" for s, v in
                       sorted(sig.items(), key=lambda kv: -kv[1]["score"])[:8]))
        return gross, max_names

    def target_weights(self, sig: dict, gross: float, max_names: int) -> dict:
        # Hysteresis: a held name gets a score bonus so borderline rank
        # flips do not churn the book (each round trip pays the 0.1%
        # venue fee plus spread, which compounds over 24 hours).
        try:
            held = set(self.positions())
        except Exception:
            held = set()
        ranked = sorted(
            sig.items(),
            key=lambda kv: -(kv[1]["score"] + (0.15 if kv[0] in held else 0.0)))
        # Relative selection: always hold the strongest names (gross, set
        # by breadth, carries the absolute-trend decision), which keeps
        # the book diversified instead of concentrated in the one name
        # whose absolute score happens to be positive.  Rank weights
        # 1/sqrt(rank) tilt to strength without letting one idiosyncratic
        # name dominate the split.
        picked = [(s, v) for s, v in ranked if v["r6"] > -0.01][:max_names]
        if not picked:
            return {"BTC-USD": min(gross, 0.12)}  # token exposure, mostly cash
        raw = {s: 1.0 / math.sqrt(rank + 1) for rank, (s, _v) in enumerate(picked)}
        total = sum(raw.values())
        weights = {}
        for symbol, w in raw.items():
            weights[symbol] = min(gross * w / total, MAX_NAME_FRAC)
        # redistribute any cap overflow to uncapped names, once
        overflow = gross - sum(weights.values())
        if overflow > 0.01:
            room = [s for s in weights if weights[s] < MAX_NAME_FRAC - 1e-9]
            for symbol in room:
                add = min(overflow / len(room), MAX_NAME_FRAC - weights[symbol])
                weights[symbol] += add
        return weights

    # -- trading ---------------------------------------------------------
    def rebalance(self, weights: dict, equity: float) -> None:
        positions = self.positions()
        threshold = max(REBALANCE_MIN_USD, REBALANCE_MIN_FRAC * equity)
        sells, buys = [], []
        for symbol in set(weights) | set(positions):
            target = weights.get(symbol, 0.0) * equity
            current = positions.get(symbol, {}).get("value", 0.0)
            delta = target - current
            if delta < -threshold and current > 0:
                sells.append((symbol, -delta, current))
            elif delta > threshold:
                buys.append((symbol, delta))
        for symbol, sell_usd, current in sorted(sells, key=lambda x: -x[1]):
            pos = positions[symbol]
            # Slice sells to the venue's per-order volume cap; the last
            # slice of a full exit uses the exact remaining quantity.
            remaining_usd = min(sell_usd, current)
            sold_frac = 0.0
            while remaining_usd > MIN_ORDER_USD * 0.5:
                slice_usd = min(ORDER_SLICE_USD, remaining_usd)
                if sell_usd >= 0.97 * current and slice_usd >= remaining_usd - 1:
                    qty_str = pos["qty_str"] if sold_frac == 0 else \
                        f"{pos['qty'] * (1 - sold_frac):.8f}".rstrip("0").rstrip(".")
                else:
                    qty = pos["qty"] * (slice_usd / current)
                    min_qty = UNIVERSE.get(symbol, ("", 0.0))[1]
                    if qty < min_qty:
                        break
                    qty_str = f"{qty:.8f}".rstrip("0").rstrip(".")
                self.place(symbol, "sell", qty=qty_str)
                sold_frac += slice_usd / current
                remaining_usd -= slice_usd
                time.sleep(2)
        for symbol, buy_usd in sorted(buys, key=lambda x: -x[1]):
            remaining_usd = buy_usd
            while remaining_usd >= MIN_ORDER_USD:
                slice_usd = min(ORDER_SLICE_USD, remaining_usd)
                self.place(symbol, "buy", notional=slice_usd)
                remaining_usd -= slice_usd
                time.sleep(2)

    def flatten(self, reason: str) -> None:
        for _round in range(6):
            positions = self.positions()
            open_positions = {s: p for s, p in positions.items() if p["qty"] > 0}
            if not open_positions:
                return
            for symbol, pos in open_positions.items():
                # one volume-cap-sized slice per round, then re-read
                if pos["value"] > ORDER_SLICE_USD and pos["value"] > 0:
                    qty = pos["qty"] * (ORDER_SLICE_USD / pos["value"])
                    qty_str = f"{qty:.8f}".rstrip("0").rstrip(".")
                else:
                    qty_str = pos["qty_str"]
                log(f"flatten ({reason}) {symbol} qty={qty_str} "
                    f"value={pos['value']:.0f}")
                self.place(symbol, "sell", qty=qty_str)
                time.sleep(2)
            time.sleep(5)

    def ensure_fills(self, now: datetime) -> None:
        """Guarantee the >=10 fills gate late in the window."""
        if now < WINDOW_END - timedelta(hours=3):
            return
        fills = self.fill_count()
        log(f"fill safeguard: fills={fills} target={TARGET_FILLS}")
        while fills < TARGET_FILLS and datetime.now(timezone.utc) < WINDOW_END - timedelta(minutes=20):
            # small BTC round trip; spread cost is tiny next to a failed gate
            if not self.place("BTC-USD", "buy", notional=600.0):
                break
            time.sleep(3)
            pos = self.positions().get("BTC-USD")
            if pos and pos["qty"] > 0:
                # sell only the round-trip slice if a larger position exists
                sell_qty = min(pos["qty"], 600.0 / max(pos["value"] / pos["qty"], 1.0))
                qty_str = f"{sell_qty:.8f}".rstrip("0").rstrip(".")
                self.place("BTC-USD", "sell", qty=qty_str)
            fills = self.fill_count()
            time.sleep(3)

    # -- main loop ---------------------------------------------------------
    def cycle(self) -> None:
        now = datetime.now(timezone.utc)
        equity = self.account()
        log(f"cycle equity={equity:.2f} ret={(equity / START_EQUITY - 1) * 100:+.3f}% "
            f"orders_sent={self.state.get('orders_sent')} seq={self.state.get('seq')}")
        if now >= SPLIT_AT and not self.state.get("split1_equity"):
            self.state["split1_equity"] = equity
            self._save_state()
            log(f"recorded split1_equity={equity:.2f}")
        if now >= WINDOW_END - timedelta(minutes=8):
            self.flatten("deadline")
            return
        if now >= WINDOW_END - timedelta(minutes=45):
            self.ensure_fills(now)
            self.flatten("pre-deadline lock-in")
            return
        sig = self.signals()
        if not sig:
            log("no signals this cycle; holding")
            return
        gross, max_names = self.gross_target(sig, equity, now)
        weights = self.target_weights(sig, gross, max_names)
        log("targets " + ",".join(f"{s}={w * 100:.1f}%" for s, w in
                                   sorted(weights.items(), key=lambda kv: -kv[1])))
        self.rebalance(weights, equity)
        self.ensure_fills(now)
        self._save_state()

    def run(self) -> int:
        poll = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "1200")))
        once = os.environ.get("ONCE", "") == "1"
        log(f"Vartek Trend Macro starting commit8={self.commit8} poll={poll}s "
            f"dry_run={self.dry_run}")
        while True:
            now = datetime.now(timezone.utc)
            if now >= WINDOW_END + timedelta(minutes=5):
                log("window over; exiting")
                return 0
            try:
                self.cycle()
            except Exception as exc:
                log(f"cycle error: {exc}")
            if once:
                return 0
            # wake near the split boundary and the deadline, not just on poll
            wake = datetime.now(timezone.utc) + timedelta(seconds=poll)
            for boundary in (SPLIT_AT, WINDOW_END - timedelta(minutes=45),
                             WINDOW_END - timedelta(minutes=8)):
                if datetime.now(timezone.utc) < boundary < wake:
                    wake = boundary + timedelta(seconds=20)
            time.sleep(max(10.0, (wake - datetime.now(timezone.utc)).total_seconds()))


if __name__ == "__main__":
    raise SystemExit(Bot().run())
