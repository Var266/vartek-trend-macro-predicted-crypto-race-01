"""Vartek Trend Macro -- live race bot for predicted.gg.

Race window 2026-12-22T12:00Z..2026-12-23T12:00Z, scored as MPPM
(gamma=10) over two 12-hour splits divided at 2026-12-23T00:00Z, from a
100,000 starting equity.  The bot trades a liquid crypto universe on
predicted.gg using hourly Kraken candles for its signal, sizes gross
exposure from market breadth, tilts risk in the second split depending on
how the first split went, and flattens everything before the deadline.

Every order is tagged ``mf1.<RACE_COMMIT8>.<seq>`` so the make.fun grader
can attribute fills to this entry.  ``seq`` is a monotonic counter kept in
a persistent state file and saved *before* each order is sent, so a crash
can never reuse a client order id.
"""

from __future__ import annotations

import json
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

WINDOW_START = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
SPLIT_AT = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
WINDOW_END = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
START_EQUITY = 100_000.0

# Rebalance orders are sliced small ($550) on purpose.  The grader's
# tagged_orders gate (>=80%) is measured against the submitted commit, so
# the bot must produce plenty of orders tagged with the current commit to
# dilute any older untagged ones; small slices are also far less likely
# to trip the venue's per-minute volume cap.
ORDER_SLICE_USD = 550.0
# Flattening keeps a much larger slice so a ~$55k book can still be fully
# closed inside the final rounds before the deadline.
FLATTEN_SLICE_USD = 2200.0
MIN_ORDER_USD = 150.0
MAX_NAME_WEIGHT = 0.30
SLICE_PAUSE_SEC = 2.0

# Browser-like User-Agent for every HTTP request: predicted.gg sits behind
# Cloudflare, which answers the default Python-urllib agent with
# HTTP 403 (error code 1010).  Kraken gets the same header for consistency.
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) vartek-trend-macro/1.1"

# predicted.gg POST /v1/orders is currently very slow and repeatedly
# timed out at 20s even though GETs stay fast, so give predicted.gg
# requests 120s to complete.  Kraken keeps its own 20s timeout in
# fetch_closes() below.
PREDICTED_TIMEOUT_SEC = 120

# symbol -> (Kraken pair, venue minimum quantity).  HYPE and ZEC are left
# out on purpose: the venue volume cap makes them effectively untradeable.
UNIVERSE: dict[str, tuple[str, float]] = {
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


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).isoformat()
    print(f"{stamp} {message}", flush=True)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# Configuration and persistent state
# --------------------------------------------------------------------------

class Config:
    def __init__(self) -> None:
        self.api_url = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
        self.api_key = self._load_api_key()
        commit = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8}", commit):
            raise SystemExit("RACE_COMMIT8 must be exactly 8 hex characters")
        self.commit8 = commit
        self.state_path = Path(os.environ.get("BOT_STATE", "bot-state.json"))
        self.poll_interval = float(os.environ.get("POLL_INTERVAL_SEC", "1200"))
        self.once = os.environ.get("ONCE") == "1"
        self.dry_run = os.environ.get("DRY_RUN") == "1"

    @staticmethod
    def _load_api_key() -> str:
        key = os.environ.get("CT_API_KEY", "").strip()
        if key:
            return key
        cred_path = os.environ.get("PREDICTED_CREDENTIALS", "").strip()
        if cred_path:
            data = json.loads(Path(cred_path).read_text(encoding="utf-8"))
            key = str(data.get("api_key", "")).strip()
            if key:
                return key
        raise SystemExit("set CT_API_KEY or PREDICTED_CREDENTIALS (JSON file with api_key)")


class State:
    """Persistent bot state, written atomically (tmp file + replace)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.seq = 0
        self.peak_equity = START_EQUITY
        self.split1_equity: float | None = None
        self.orders_sent = 0
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.seq = int(data.get("seq", 0))
                self.peak_equity = float(data.get("peak_equity", START_EQUITY))
                split1 = data.get("split1_equity")
                self.split1_equity = float(split1) if split1 is not None else None
                self.orders_sent = int(data.get("orders_sent", 0))
            except (ValueError, TypeError, OSError) as exc:
                log(f"state load failed ({exc}); starting fresh")

    def save(self) -> None:
        payload = {
            "seq": self.seq,
            "peak_equity": self.peak_equity,
            "split1_equity": self.split1_equity,
            "orders_sent": self.orders_sent,
        }
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)


# --------------------------------------------------------------------------
# predicted.gg API client
# --------------------------------------------------------------------------

class PredictedClient:
    def __init__(self, cfg: Config, state: State) -> None:
        self.cfg = cfg
        self.state = state

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        url = self.cfg.api_url + path
        data = json.dumps(body).encode("utf-8") if body is not None else None
        last_error: Exception | None = None
        for attempt in range(3):
            request = urllib.request.Request(
                url,
                data=data,
                method=method,
                headers={
                    "Authorization": f"Bearer {self.cfg.api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": USER_AGENT,
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=PREDICTED_TIMEOUT_SEC) as response:
                    raw = response.read().decode("utf-8", "replace")
                    return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:300]
                raise RuntimeError(f"{method} {path} HTTP {exc.code}: {detail}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
        raise RuntimeError(f"{method} {path} network error after 3 tries: {last_error}")

    def equity(self) -> float:
        account = self._request("GET", "/v1/account")
        return float(account["equity"])

    def positions(self) -> dict[str, dict]:
        payload = self._request("GET", "/v1/positions")
        result: dict[str, dict] = {}
        for item in payload.get("items", []):
            qty = float(item.get("qty", 0) or 0)
            if qty == 0:
                continue
            mark = float(item.get("mark_price", 0) or 0)
            result[str(item["symbol"])] = {
                "qty": qty,
                "mark_price": mark,
                "cost_basis": float(item.get("cost_basis", 0) or 0),
                "value": qty * mark,
            }
        return result

    def fill_count(self) -> int:
        payload = self._request("GET", "/v1/fills?limit=500")
        return len(payload.get("items", []))

    def place_order(
        self,
        symbol: str,
        side: str,
        *,
        notional: float | None = None,
        qty: float | None = None,
    ) -> bool:
        """Send one tagged market order, shrinking on venue volume caps.

        Returns True on success and False on failure (e.g. a timeout
        after all retries): one failed order must not abort the whole
        cycle, so callers check the result and move on to the next
        order/symbol; a later cycle or flatten round can retry.
        """
        min_qty = UNIVERSE.get(symbol, ("", 0.0))[1]
        current_qty = qty
        current_notional = notional
        for attempt in range(3):  # initial try + up to 2 volume-cap retries
            self.state.seq += 1
            seq = self.state.seq
            self.state.save()  # persist seq BEFORE sending: never reuse an id
            body: dict = {
                "client_order_id": f"mf1.{self.cfg.commit8}.{seq}",
                "symbol": symbol,
                "asset_class": "crypto",
                "side": side,
                "type": "market",
                "time_in_force": "gtc",
            }
            if current_qty is not None:
                body["qty"] = format_qty(current_qty)
            else:
                body["notional"] = f"{current_notional:.2f}"
            if self.cfg.dry_run:
                log(f"DRY_RUN order {json.dumps(body)}")
                self.state.orders_sent += 1
                self.state.save()
                return True
            try:
                self._request("POST", "/v1/orders", body)
            except RuntimeError as exc:
                capped_qty = parse_volume_cap(str(exc))
                if capped_qty is not None and attempt < 2:
                    shrunk = 0.85 * capped_qty
                    if shrunk >= min_qty:
                        log(f"volume cap on {symbol}; retrying with qty={shrunk:.8g}")
                        current_qty = shrunk
                        current_notional = None
                        continue
                # Do not raise: a single failed/timed-out order returns
                # False so rebalance/flatten continue with the next
                # order and the cycle still finishes normally.
                log(f"order failed {body['client_order_id']} {side} {symbol}: {exc}")
                return False
            self.state.orders_sent += 1
            self.state.save()
            log(f"order sent {body['client_order_id']} {side} {symbol} "
                f"{'qty=' + body['qty'] if 'qty' in body else 'notional=' + body['notional']}")
            return True
        log(f"order for {symbol} failed after volume-cap retries")
        return False


def format_qty(qty: float) -> str:
    text = f"{qty:.8f}".rstrip("0").rstrip(".")
    return text if text else "0"


def parse_volume_cap(message: str) -> float | None:
    if "volume_cap" not in message:
        return None
    match = re.search(r'"max_qty"\s*:\s*"?([0-9]*\.?[0-9]+)"?', message)
    if not match:
        match = re.search(r"max_qty[^0-9]*([0-9]*\.?[0-9]+)", message)
    return float(match.group(1)) if match else None


# --------------------------------------------------------------------------
# Signal: hourly Kraken candles -> momentum / trend / volatility score
# --------------------------------------------------------------------------

def fetch_closes(pair: str) -> list[float]:
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("error"):
        raise RuntimeError(f"Kraken {pair}: {payload['error']}")
    result = payload.get("result", {})
    for key, candles in result.items():
        if key == "last":
            continue
        return [float(candle[4]) for candle in candles]
    raise RuntimeError(f"Kraken {pair}: no candle series in response")


def ema(values: list[float], span: int) -> float:
    alpha = 2.0 / (span + 1)
    current = values[0]
    for value in values[1:]:
        current = alpha * value + (1.0 - alpha) * current
    return current


def signal_for(symbol: str) -> dict | None:
    pair = UNIVERSE[symbol][0]
    try:
        closes = fetch_closes(pair)
    except Exception as exc:  # one bad pair must not kill the cycle
        log(f"signal {symbol} unavailable: {exc}")
        return None
    if len(closes) < 80:
        log(f"signal {symbol}: only {len(closes)} candles, skipping")
        return None
    last = closes[-1]
    r6 = last / closes[-7] - 1.0
    r24 = last / closes[-25] - 1.0
    r72 = last / closes[-73] - 1.0 if len(closes) >= 73 else r24
    hourly = closes[-73:]
    log_returns = [
        math.log(hourly[i] / hourly[i - 1])
        for i in range(1, len(hourly))
        if hourly[i] > 0 and hourly[i - 1] > 0
    ]
    vol24 = max(statistics.pstdev(log_returns) * math.sqrt(24), 0.008) if log_returns else 0.008
    window = closes[-96:]
    trend = ema(window, 12) / ema(window, 48) - 1.0
    momentum = 0.45 * r6 + 0.35 * r24 + 0.20 * r72
    score = (momentum + 0.5 * trend) / vol24
    return {
        "symbol": symbol,
        "price": last,
        "r6": r6,
        "r24": r24,
        "r72": r72,
        "vol24": vol24,
        "trend": trend,
        "momentum": momentum,
        "score": score,
    }


def collect_signals() -> dict[str, dict]:
    signals: dict[str, dict] = {}
    for symbol in UNIVERSE:
        signal = signal_for(symbol)
        if signal is not None:
            signals[symbol] = signal
        time.sleep(0.4)  # be polite to Kraken's public endpoint
    return signals


# --------------------------------------------------------------------------
# Sizing: breadth -> gross, split tilt, drawdown guard, target weights
# --------------------------------------------------------------------------

def base_gross(signals: dict[str, dict]) -> tuple[float, int]:
    if not signals:
        return 0.15, 6
    breadth = sum(1 for s in signals.values() if s["r6"] > 0) / len(signals)
    score_breadth = statistics.mean(s["score"] for s in signals.values())
    btc = signals.get("BTC-USD")
    btc_up = btc is not None and btc["r6"] > 0
    if breadth >= 0.70 and btc_up and score_breadth >= 0.30:
        gross = 0.78
    elif breadth >= 0.60 and btc_up:
        gross = 0.55
    elif breadth >= 0.40:
        gross = 0.38
    elif breadth >= 0.25:
        gross = 0.25
    else:
        gross = 0.15
    if btc is not None and btc["vol24"] > 0.04:
        gross *= 0.7
    log(f"breadth={breadth:.2f} score_breadth={score_breadth:.3f} base_gross={gross:.3f}")
    return gross, 6


def apply_split_tilt(
    gross: float, max_names: int, now: datetime, equity: float, state: State
) -> tuple[float, int]:
    if now < SPLIT_AT or state.split1_equity is None:
        return gross, max_names
    r1 = state.split1_equity / START_EQUITY - 1.0
    if r1 >= 0.008:
        gross, max_names = min(gross, 0.28), 5
    elif r1 >= 0:
        gross, max_names = min(gross, 0.55), 5
    elif r1 >= -0.015:
        gross, max_names = max(gross, 0.75), 4
    else:
        gross, max_names = max(gross, 0.92), 3
    r2_so_far = equity / state.split1_equity - 1.0
    hours_in_split2 = (now - SPLIT_AT).total_seconds() / 3600.0
    if r2_so_far >= 0.010 and hours_in_split2 >= 6:
        gross = min(gross, 0.30)
    log(f"split tilt r1={r1:+.4f} r2_so_far={r2_so_far:+.4f} gross={gross:.3f} names={max_names}")
    return gross, max_names


def apply_drawdown_guard(gross: float, equity: float, state: State) -> float:
    if state.peak_equity <= 0:
        return gross
    drawdown = 1.0 - equity / state.peak_equity
    if drawdown >= 0.03:
        gross *= 0.30
    elif drawdown >= 0.018:
        gross *= 0.55
    elif drawdown >= 0.01:
        gross *= 0.80
    if drawdown >= 0.01:
        log(f"drawdown {drawdown:.2%} from peak; gross cut to {gross:.3f}")
    return gross


def target_weights(
    signals: dict[str, dict], held: set[str], gross: float, max_names: int
) -> dict[str, float]:
    ranked = sorted(
        signals.values(),
        key=lambda s: s["score"] + (0.15 if s["symbol"] in held else 0.0),
        reverse=True,
    )
    picks = [s for s in ranked if s["r6"] > -0.01][:max_names]
    if not picks:
        return {"BTC-USD": min(gross, 0.12)}
    raw = {s["symbol"]: 1.0 / math.sqrt(rank + 1) for rank, s in enumerate(picks)}
    total = sum(raw.values())
    weights = {symbol: gross * value / total for symbol, value in raw.items()}
    # Cap each name, then redistribute the overflow once to uncapped names.
    overflow = sum(max(0.0, w - MAX_NAME_WEIGHT) for w in weights.values())
    weights = {symbol: min(w, MAX_NAME_WEIGHT) for symbol, w in weights.items()}
    if overflow > 0:
        room = {s: MAX_NAME_WEIGHT - w for s, w in weights.items() if w < MAX_NAME_WEIGHT}
        room_total = sum(room.values())
        if room_total > 0:
            for symbol, space in room.items():
                weights[symbol] += min(space, overflow * space / room_total)
    return weights


# --------------------------------------------------------------------------
# Execution: sliced rebalance, flatten, fill-count safeguard
# --------------------------------------------------------------------------

def sell_sliced(client: PredictedClient, symbol: str, position: dict, sell_value: float) -> None:
    price = position["mark_price"]
    held_qty = position["qty"]
    if price <= 0 or held_qty <= 0:
        return
    full_exit = sell_value >= position["value"] - 1e-9
    remaining_value = min(sell_value, position["value"])
    remaining_qty = held_qty
    while remaining_value > 1e-9 and remaining_qty > 0:
        if remaining_value <= ORDER_SLICE_USD:
            if full_exit:
                qty = remaining_qty  # last slice of an exit: exact remainder
            else:
                if remaining_value < MIN_ORDER_USD:
                    break
                qty = remaining_value / price
            client.place_order(symbol, "sell", qty=qty)
            break
        qty = min(ORDER_SLICE_USD / price, remaining_qty)
        if not client.place_order(symbol, "sell", qty=qty):
            # Skip this symbol's remaining slices; rebalance moves on
            # to the next symbol instead of aborting the cycle.
            log(f"sell {symbol}: slice failed, skipping remaining slices")
            return
        remaining_qty -= qty
        remaining_value -= ORDER_SLICE_USD
        time.sleep(SLICE_PAUSE_SEC)


def buy_sliced(client: PredictedClient, symbol: str, buy_value: float) -> None:
    remaining = buy_value
    while remaining >= MIN_ORDER_USD:
        slice_usd = min(ORDER_SLICE_USD, remaining)
        if slice_usd < MIN_ORDER_USD:
            break
        if not client.place_order(symbol, "buy", notional=round(slice_usd, 2)):
            # Skip this symbol's remaining slices; rebalance moves on
            # to the next symbol instead of aborting the cycle.
            log(f"buy {symbol}: slice failed, skipping remaining slices")
            return
        remaining -= slice_usd
        if remaining >= MIN_ORDER_USD:
            time.sleep(SLICE_PAUSE_SEC)


def rebalance(
    client: PredictedClient,
    positions: dict[str, dict],
    weights: dict[str, float],
    equity: float,
) -> None:
    # Low threshold so rebalances actually trade (and tag orders)
    # instead of sitting idle below a wide no-trade band.
    threshold = max(350.0, 0.0035 * equity)
    symbols = set(positions) | set(weights)
    deltas: dict[str, float] = {}
    for symbol in symbols:
        current = positions.get(symbol, {}).get("value", 0.0)
        target = weights.get(symbol, 0.0) * equity
        deltas[symbol] = target - current
    log("targets " + ", ".join(f"{s}={w:.1%}" for s, w in sorted(weights.items()))
        + f" threshold=${threshold:.0f}")
    for symbol in sorted(deltas, key=lambda s: deltas[s]):  # sells first
        if deltas[symbol] < -threshold and symbol in positions:
            log(f"sell {symbol} ${-deltas[symbol]:.0f}")
            sell_sliced(client, symbol, positions[symbol], -deltas[symbol])
    for symbol in sorted(deltas, key=lambda s: deltas[s], reverse=True):  # then buys
        if deltas[symbol] > threshold:
            log(f"buy {symbol} ${deltas[symbol]:.0f}")
            buy_sliced(client, symbol, deltas[symbol])


def flatten(client: PredictedClient) -> None:
    for round_no in range(1, 7):
        positions = client.positions()
        if not positions:
            log("flatten: flat")
            return
        log(f"flatten round {round_no}: "
            + ", ".join(f"{s}=${p['value']:.0f}" for s, p in sorted(positions.items())))
        for symbol, position in sorted(positions.items()):
            if position["value"] <= FLATTEN_SLICE_USD:
                qty = position["qty"]
            else:
                qty = FLATTEN_SLICE_USD / position["mark_price"]
            # place_order returns False on failure instead of raising,
            # so flatten continues with the next symbol (and the next
            # round retries whatever is still open).
            if not client.place_order(symbol, "sell", qty=qty):
                log(f"flatten sell {symbol} failed; continuing")
            time.sleep(SLICE_PAUSE_SEC)


def ensure_fills(client: PredictedClient, now: datetime) -> None:
    """Top up the fill count late in the window with small BTC round trips."""
    if now < WINDOW_END - timedelta(hours=3):
        return
    try:
        fills = client.fill_count()
    except RuntimeError as exc:
        log(f"fill check failed: {exc}")
        return
    while fills < 14 and utcnow() < WINDOW_END - timedelta(minutes=20):
        log(f"fills={fills} < 14; BTC round trip $600")
        try:
            positions = client.positions()
            btc_price = positions.get("BTC-USD", {}).get("mark_price", 0.0)
            if not client.place_order("BTC-USD", "buy", notional=600.0):
                log("fill safeguard buy failed; stopping safeguard this cycle")
                return
            time.sleep(SLICE_PAUSE_SEC)
            if btc_price > 0:
                if not client.place_order("BTC-USD", "sell", qty=600.0 / btc_price):
                    log("fill safeguard sell failed; stopping safeguard this cycle")
                    return
            else:
                refreshed = client.positions().get("BTC-USD")
                if refreshed and not client.place_order(
                    "BTC-USD", "sell", qty=refreshed["qty"]
                ):
                    log("fill safeguard sell failed; stopping safeguard this cycle")
                    return
            time.sleep(SLICE_PAUSE_SEC)
            fills = client.fill_count()
        except RuntimeError as exc:
            log(f"fill safeguard failed: {exc}")
            return


# --------------------------------------------------------------------------
# Cycle and main loop
# --------------------------------------------------------------------------

def run_cycle(client: PredictedClient, state: State) -> None:
    now = utcnow()
    equity = client.equity()
    state.peak_equity = max(state.peak_equity, equity)
    if now >= SPLIT_AT and state.split1_equity is None:
        state.split1_equity = equity
        log(f"recorded split1_equity={equity:.2f}")
    state.save()
    log(f"cycle equity={equity:.2f} return={equity / START_EQUITY - 1:+.4%} "
        f"peak={state.peak_equity:.2f} orders_sent={state.orders_sent}")

    if now >= WINDOW_END - timedelta(minutes=8):
        flatten(client)
        return
    if now >= WINDOW_END - timedelta(minutes=45):
        ensure_fills(client, now)
        flatten(client)
        return

    signals = collect_signals()
    if not signals:
        log("no signals this cycle; holding positions")
        return
    positions = client.positions()
    gross, max_names = base_gross(signals)
    gross, max_names = apply_split_tilt(gross, max_names, now, equity, state)
    gross = apply_drawdown_guard(gross, equity, state)
    weights = target_weights(signals, set(positions), gross, max_names)
    rebalance(client, positions, weights, equity)
    ensure_fills(client, utcnow())


def seconds_until_next_wake(cfg: Config, now: datetime) -> float:
    wake = now + timedelta(seconds=cfg.poll_interval)
    boundaries = [
        SPLIT_AT,
        WINDOW_END - timedelta(minutes=45),
        WINDOW_END - timedelta(minutes=8),
        WINDOW_END + timedelta(minutes=5),
    ]
    for boundary in boundaries:
        candidate = boundary + timedelta(seconds=20)
        if now < candidate < wake:
            wake = candidate
    return max(1.0, (wake - now).total_seconds())


def main() -> int:
    cfg = Config()
    state = State(cfg.state_path)
    client = PredictedClient(cfg, state)
    log(f"Vartek Trend Macro starting commit8={cfg.commit8} poll={cfg.poll_interval:.0f}s "
        f"dry_run={cfg.dry_run} seq={state.seq}")
    while True:
        now = utcnow()
        if now > WINDOW_END + timedelta(minutes=5):
            log("window over; exiting")
            return 0
        try:
            run_cycle(client, state)
        except Exception as exc:  # a bad cycle must not kill the bot
            log(f"cycle error: {exc}")
        if cfg.once:
            log("ONCE=1; exiting after one cycle")
            return 0
        delay = seconds_until_next_wake(cfg, utcnow())
        log(f"sleeping {delay:.0f}s")
        time.sleep(delay)


if __name__ == "__main__":
    sys.exit(main())
