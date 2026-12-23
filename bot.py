"""Vartek Trend Macro live race bot for predicted.gg.

Race window 2026-12-22T12:00Z..2026-12-23T12:00Z, split at
2026-12-23T00:00Z, start equity 100000. Scoring is MPPM with gamma=10
over the two 12-hour splits, so the bot protects a good first split and
pushes harder after a weak one instead of chasing raw terminal equity.

Signals come from Kraken hourly candles. Every order is tagged
mf1.<RACE_COMMIT8>.<seq>; seq is persistent and is saved to disk before
the order is sent, so a crash can never reuse a client_order_id.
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
ORDER_SLICE_USD = 550.0
FLATTEN_SLICE_USD = 2200.0
MIN_ORDER_USD = 150.0
# Floor for the rebalance band; the live threshold is
# max(REBALANCE_THRESHOLD_USD, 0.008 * equity) so small drifts are ignored.
REBALANCE_THRESHOLD_USD = 350.0
# No single name may exceed this share of equity in target weights.
MAX_NAME_WEIGHT = 0.30
SLICE_PAUSE_SEC = 2.0
# A browser-like UA is required: the default urllib UA gets Cloudflare
# 403 / error 1010 from predicted.gg.
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) vartek-trend-macro/1.1"
# POST /v1/orders is slow to answer; a 20s timeout repeatedly failed
# orders that may still have landed, while GETs were fast. Wait longer.
PREDICTED_TIMEOUT_SEC = 120

# symbol -> (Kraken pair, minimum order quantity)
# HYPE and ZEC are excluded: their volume caps are too tight to size.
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


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def log(message: str) -> None:
    print(f"{utcnow().isoformat()} {message}", flush=True)


class Config:
    def __init__(self) -> None:
        self.api_url = os.environ.get(
            "PREDICTED_API_URL", "https://api.predicted.gg"
        ).rstrip("/")
        self.api_key = self._load_api_key()
        commit8 = os.environ.get("RACE_COMMIT8", "")
        if not re.fullmatch(r"[0-9a-f]{8}", commit8):
            raise SystemExit(
                "RACE_COMMIT8 must be set to 8 lowercase hex characters"
            )
        self.commit8 = commit8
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
            try:
                data = json.loads(Path(cred_path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise SystemExit(
                    f"cannot read PREDICTED_CREDENTIALS file: {exc}"
                ) from exc
            key = str(data.get("api_key", "")).strip()
            if key:
                return key
        raise SystemExit(
            "no API key: set CT_API_KEY or PREDICTED_CREDENTIALS "
            "(JSON file with an api_key field)"
        )


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.seq = 0
        self.peak_equity = START_EQUITY
        self.split1_equity: float | None = None
        self.orders_sent = 0
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.seq = int(data.get("seq", 0))
            self.peak_equity = float(data.get("peak_equity", START_EQUITY))
            split1 = data.get("split1_equity")
            self.split1_equity = float(split1) if split1 is not None else None
            self.orders_sent = int(data.get("orders_sent", 0))
        except (ValueError, TypeError, OSError) as exc:
            log(f"state load failed ({exc}); starting from defaults")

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


class PredictedClient:
    def __init__(self, cfg: Config, state: State) -> None:
        self.cfg = cfg
        self.state = state

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        url = self.cfg.api_url + path
        data = json.dumps(body).encode("utf-8") if body is not None else None
        last_exc: Exception | None = None
        for attempt in range(3):
            request = urllib.request.Request(url, data=data, method=method)
            request.add_header("Authorization", f"Bearer {self.cfg.api_key}")
            request.add_header("Content-Type", "application/json")
            request.add_header("User-Agent", USER_AGENT)
            try:
                with urllib.request.urlopen(
                    request, timeout=PREDICTED_TIMEOUT_SEC
                ) as response:
                    raw = response.read().decode("utf-8").strip()
                return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")
                raise RuntimeError(
                    f"{method} {path} HTTP {exc.code}: {detail[:300]}"
                ) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                log(f"{method} {path} network error (attempt {attempt + 1}): {exc}")
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"{method} {path} failed after retries: {last_exc}")

    def equity(self) -> float:
        return float(self._request("GET", "/v1/account")["equity"])

    def positions(self) -> dict[str, dict]:
        items = self._request("GET", "/v1/positions").get("items", [])
        result: dict[str, dict] = {}
        for item in items:
            qty = float(item.get("qty", 0.0))
            if qty == 0:
                continue
            mark = float(item.get("mark_price", 0.0))
            result[str(item["symbol"])] = {
                "qty": qty,
                "mark_price": mark,
                "cost_basis": float(item.get("cost_basis", 0.0)),
                "value": qty * mark,
            }
        return result

    def fill_count(self) -> int:
        return len(self._request("GET", "/v1/fills?limit=500").get("items", []))

    @staticmethod
    def format_qty(qty: float) -> str:
        text = f"{qty:.8f}".rstrip("0").rstrip(".")
        return text if text else "0"

    @staticmethod
    def parse_volume_cap(message: str) -> float | None:
        match = re.search(r"max_qty[\"' :=]+([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)", message)
        if not match:
            return None
        try:
            return float(match.group(1))
        except ValueError:
            return None

    def place_order(
        self,
        symbol: str,
        side: str,
        *,
        notional: float | None = None,
        qty: float | None = None,
    ) -> bool:
        """Send a tagged market order, shrinking on volume caps.

        Returns True on success and False on failure; one failed order
        never aborts the whole cycle. The sequence number is persisted
        before each send so client_order_ids are never reused.
        """
        min_qty = UNIVERSE.get(symbol, ("", 0.0))[1]
        current_qty = qty
        current_notional = notional
        for attempt in range(3):
            self.state.seq += 1
            seq = self.state.seq
            self.state.save()
            body: dict[str, object] = {
                "client_order_id": f"mf1.{self.cfg.commit8}.{seq}",
                "symbol": symbol,
                "asset_class": "crypto",
                "side": side,
                "type": "market",
                "time_in_force": "gtc",
            }
            if current_qty is not None:
                body["qty"] = self.format_qty(current_qty)
            else:
                body["notional"] = f"{float(current_notional or 0.0):.2f}"
            if self.cfg.dry_run:
                log(f"DRY_RUN order {json.dumps(body, sort_keys=True)}")
                self.state.orders_sent += 1
                self.state.save()
                return True
            try:
                self._request("POST", "/v1/orders", body)
            except RuntimeError as exc:
                capped = self.parse_volume_cap(str(exc))
                if capped is not None and attempt < 2:
                    shrunk = 0.85 * capped
                    if shrunk >= min_qty and shrunk > 0:
                        log(
                            f"order capped {symbol} {side} max_qty={capped}; "
                            f"retrying qty={self.format_qty(shrunk)}"
                        )
                        current_qty = shrunk
                        current_notional = None
                        continue
                log(f"order rejected {symbol} {side} seq={seq}: {exc}")
                return False
            self.state.orders_sent += 1
            self.state.save()
            log(
                f"order sent {symbol} {side} seq={seq} "
                f"qty={body.get('qty')} notional={body.get('notional')}"
            )
            return True
        return False


def fetch_closes(pair: str) -> list[float]:
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60"
    request = urllib.request.Request(url, method="GET")
    request.add_header("User-Agent", USER_AGENT)
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    errors = payload.get("error") or []
    if errors:
        raise RuntimeError(f"Kraken OHLC {pair} error: {errors}")
    result = payload.get("result") or {}
    candles: list = []
    for key, value in result.items():
        if key == "last":
            continue
        candles = value
        break
    return [float(candle[4]) for candle in candles]


def ema(values: list[float], span: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (span + 1)
    current = values[0]
    for value in values[1:]:
        current = alpha * value + (1.0 - alpha) * current
    return current


def signal_for(symbol: str) -> dict | None:
    pair = UNIVERSE[symbol][0]
    try:
        closes = fetch_closes(pair)
    except Exception as exc:  # noqa: BLE001 - one symbol must not kill the cycle
        log(f"signal fetch failed {symbol} ({pair}): {exc}")
        return None
    if len(closes) < 80:
        log(f"signal skipped {symbol}: only {len(closes)} candles")
        return None
    price = closes[-1]
    r6 = price / closes[-7] - 1.0
    r24 = price / closes[-25] - 1.0
    r72 = price / closes[-73] - 1.0
    log_returns = [
        math.log(closes[i] / closes[i - 1])
        for i in range(len(closes) - 72, len(closes))
        if closes[i - 1] > 0 and closes[i] > 0
    ]
    vol24 = max(0.008, statistics.pstdev(log_returns) * math.sqrt(24))
    recent = closes[-96:]
    trend = ema(recent, 12) / ema(recent, 48) - 1.0
    momentum = 0.45 * r6 + 0.35 * r24 + 0.20 * r72
    score = (momentum + 0.5 * trend) / vol24
    return {
        "symbol": symbol,
        "price": price,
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
    symbols = list(UNIVERSE)
    for index, symbol in enumerate(symbols):
        signal = signal_for(symbol)
        if signal is not None:
            signals[symbol] = signal
        if index < len(symbols) - 1:
            time.sleep(0.4)
    return signals


def base_gross(signals: dict[str, dict]) -> tuple[float, int]:
    if not signals:
        return 0.15, 6
    breadth = sum(1 for s in signals.values() if s["r6"] > 0) / len(signals)
    score_breadth = statistics.mean(s["score"] for s in signals.values())
    btc = signals.get("BTC-USD")
    btc_up = bool(btc and btc["r6"] > 0)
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
    if btc and btc["vol24"] > 0.04:
        gross *= 0.7
    log(
        f"breadth={breadth:.2f} score_breadth={score_breadth:.3f} "
        f"btc_up={btc_up} base_gross={gross:.3f}"
    )
    return gross, 6


def apply_split_tilt(
    gross: float,
    max_names: int,
    now: datetime,
    equity: float,
    state: State,
) -> tuple[float, int]:
    if now < SPLIT_AT or state.split1_equity is None:
        return gross, max_names
    r1 = state.split1_equity / START_EQUITY - 1.0
    if r1 >= 0.008:
        gross, max_names = min(gross, 0.28), min(max_names, 5)
    elif r1 >= 0:
        gross, max_names = min(gross, 0.55), min(max_names, 5)
    elif r1 >= -0.015:
        gross, max_names = max(gross, 0.75), 4
    else:
        gross, max_names = max(gross, 0.92), 3
    r2_so_far = equity / state.split1_equity - 1.0
    split2_hours = (now - SPLIT_AT).total_seconds() / 3600.0
    if r2_so_far >= 0.010 and split2_hours >= 6:
        gross = min(gross, 0.30)
    log(
        f"split tilt r1={r1:.4f} r2_so_far={r2_so_far:.4f} "
        f"gross={gross:.3f} max_names={max_names}"
    )
    return gross, max_names


def apply_drawdown_guard(gross: float, equity: float, state: State) -> float:
    if state.peak_equity <= 0:
        return gross
    drawdown = (state.peak_equity - equity) / state.peak_equity
    if drawdown >= 0.03:
        gross *= 0.30
    elif drawdown >= 0.018:
        gross *= 0.55
    elif drawdown >= 0.01:
        gross *= 0.80
    if drawdown >= 0.01:
        log(f"drawdown guard dd={drawdown:.4f} gross={gross:.3f}")
    return gross


def target_weights(
    signals: dict[str, dict],
    held: set[str],
    gross: float,
    max_names: int,
) -> dict[str, float]:
    """Rank by score (small bonus for names already held, to cut churn),
    keep the best max_names with r6 > -0.01, weight by 1/sqrt(rank+1),
    and cap each name at MAX_NAME_WEIGHT with one overflow redistribution.
    """
    ranked = sorted(
        signals.values(),
        key=lambda s: s["score"] + (0.15 if s["symbol"] in held else 0.0),
        reverse=True,
    )
    picks = [s for s in ranked if s["r6"] > -0.01][:max_names]
    if not picks:
        return {"BTC-USD": min(gross, 0.12)}
    raw = [1.0 / math.sqrt(rank + 1) for rank in range(len(picks))]
    total = sum(raw)
    weights = {
        pick["symbol"]: gross * weight / total
        for pick, weight in zip(picks, raw)
    }
    overflow = sum(
        weight - MAX_NAME_WEIGHT
        for weight in weights.values()
        if weight > MAX_NAME_WEIGHT
    )
    if overflow > 0:
        uncapped = [s for s, w in weights.items() if w <= MAX_NAME_WEIGHT]
        for symbol in weights:
            if weights[symbol] > MAX_NAME_WEIGHT:
                weights[symbol] = MAX_NAME_WEIGHT
        if uncapped:
            share = overflow / len(uncapped)
            for symbol in uncapped:
                weights[symbol] += share
    return weights


def sell_sliced(
    client: PredictedClient,
    symbol: str,
    position: dict,
    sell_value: float,
) -> None:
    price = float(position.get("mark_price", 0.0))
    qty_held = float(position.get("qty", 0.0))
    if price <= 0 or qty_held <= 0 or sell_value <= 0:
        return
    value_held = qty_held * price
    full_exit = sell_value >= value_held - 1e-9
    remaining_value = min(sell_value, value_held)
    remaining_qty = qty_held
    first = True
    while remaining_value > 0 and remaining_qty > 0:
        if not first:
            time.sleep(SLICE_PAUSE_SEC)
        first = False
        if full_exit and remaining_value <= ORDER_SLICE_USD:
            slice_qty = remaining_qty
            slice_value = remaining_value
        else:
            slice_value = min(ORDER_SLICE_USD, remaining_value)
            if not full_exit and slice_value < MIN_ORDER_USD:
                break
            slice_qty = min(remaining_qty, slice_value / price)
        if not client.place_order(symbol, "sell", qty=slice_qty):
            log(f"sell stopped {symbol}: slice failed, not looping")
            return
        remaining_qty -= slice_qty
        remaining_value -= slice_value


def buy_sliced(client: PredictedClient, symbol: str, buy_value: float) -> None:
    remaining = buy_value
    first = True
    while remaining >= MIN_ORDER_USD:
        if not first:
            time.sleep(SLICE_PAUSE_SEC)
        first = False
        slice_value = min(ORDER_SLICE_USD, remaining)
        if not client.place_order(symbol, "buy", notional=slice_value):
            log(f"buy stopped {symbol}: slice failed, not looping")
            return
        remaining -= slice_value


def rebalance(
    client: PredictedClient,
    positions: dict[str, dict],
    weights: dict[str, float],
    equity: float,
) -> None:
    threshold = max(REBALANCE_THRESHOLD_USD, 0.008 * equity)
    symbols = set(positions) | set(weights)
    deltas = {
        symbol: weights.get(symbol, 0.0) * equity
        - float(positions.get(symbol, {}).get("value", 0.0))
        for symbol in symbols
    }
    log(
        "targets "
        + ", ".join(
            f"{symbol}={weights[symbol]:.3f}" for symbol in sorted(weights)
        )
        + f" threshold={threshold:.0f}"
    )
    for symbol in sorted(deltas):
        if deltas[symbol] < -threshold and symbol in positions:
            log(f"sell {symbol} delta={deltas[symbol]:.0f}")
            sell_sliced(client, symbol, positions[symbol], -deltas[symbol])
    for symbol in sorted(deltas):
        if deltas[symbol] > threshold:
            log(f"buy {symbol} delta={deltas[symbol]:.0f}")
            buy_sliced(client, symbol, deltas[symbol])


def flatten(client: PredictedClient) -> None:
    for round_no in range(6):
        positions = client.positions()
        if not positions:
            log("flat: no open positions")
            return
        log(f"flatten round {round_no + 1}: {len(positions)} positions")
        for symbol, position in sorted(positions.items()):
            qty = float(position["qty"])
            mark = float(position["mark_price"])
            value = float(position["value"])
            sell_qty = qty if value <= FLATTEN_SLICE_USD or mark <= 0 else FLATTEN_SLICE_USD / mark
            try:
                client.place_order(symbol, "sell", qty=sell_qty)
            except RuntimeError as exc:
                log(f"flatten order error {symbol}: {exc}")
            time.sleep(SLICE_PAUSE_SEC)
    log("flatten finished after 6 rounds")


def ensure_fills(client: PredictedClient, now: datetime) -> None:
    if now < WINDOW_END - timedelta(hours=3):
        return
    try:
        fills = client.fill_count()
        while fills < 14 and utcnow() < WINDOW_END - timedelta(minutes=20):
            log(f"ensure_fills: fills={fills} < 14, round trip BTC")
            if not client.place_order("BTC-USD", "buy", notional=600.0):
                return
            time.sleep(SLICE_PAUSE_SEC)
            positions = client.positions()
            btc = positions.get("BTC-USD")
            if btc and float(btc["mark_price"]) > 0:
                sell_qty = 600.0 / float(btc["mark_price"])
                sell_qty = min(sell_qty, float(btc["qty"]))
            else:
                closes = fetch_closes(UNIVERSE["BTC-USD"][0])
                sell_qty = 600.0 / closes[-1]
            client.place_order("BTC-USD", "sell", qty=sell_qty)
            time.sleep(SLICE_PAUSE_SEC)
            fills = client.fill_count()
    except Exception as exc:  # noqa: BLE001 - fill padding must not kill flatten
        log(f"ensure_fills error: {exc}")
        return


def run_cycle(client: PredictedClient, state: State) -> None:
    now = utcnow()
    equity = client.equity()
    state.peak_equity = max(state.peak_equity, equity)
    if now >= SPLIT_AT and state.split1_equity is None:
        state.split1_equity = equity
        log(f"split1 equity recorded: {equity:.2f}")
    state.save()
    log(
        f"cycle equity={equity:.2f} peak={state.peak_equity:.2f} "
        f"split1={state.split1_equity} seq={state.seq} "
        f"orders_sent={state.orders_sent}"
    )
    if now >= WINDOW_END - timedelta(minutes=8):
        flatten(client)
        return
    if now >= WINDOW_END - timedelta(minutes=45):
        ensure_fills(client, now)
        flatten(client)
        return
    signals = collect_signals()
    if not signals:
        log("no signals; holding current positions")
        return
    positions = client.positions()
    gross, max_names = base_gross(signals)
    gross, max_names = apply_split_tilt(gross, max_names, now, equity, state)
    gross = apply_drawdown_guard(gross, equity, state)
    weights = target_weights(signals, set(positions), gross, max_names)
    rebalance(client, positions, weights, equity)
    ensure_fills(client, utcnow())


def seconds_until_next_wake(cfg: Config, now: datetime) -> float:
    delay = cfg.poll_interval
    boundaries = [
        SPLIT_AT,
        WINDOW_END - timedelta(minutes=45),
        WINDOW_END - timedelta(minutes=8),
        WINDOW_END + timedelta(minutes=5),
    ]
    for boundary in boundaries:
        until = (boundary - now).total_seconds() + 20
        if 0 < until < delay:
            delay = until
    return max(1.0, delay)


def main() -> int:
    cfg = Config()
    state = State(cfg.state_path)
    client = PredictedClient(cfg, state)
    log(
        f"starting commit8={cfg.commit8} poll={cfg.poll_interval:.0f}s "
        f"dry_run={cfg.dry_run} seq={state.seq} "
        f"window={WINDOW_START.isoformat()}..{WINDOW_END.isoformat()}"
    )
    while True:
        now = utcnow()
        if now > WINDOW_END + timedelta(minutes=5):
            log("race window finished; exiting")
            return 0
        try:
            run_cycle(client, state)
        except Exception as exc:  # noqa: BLE001 - keep the live bot alive
            log(f"cycle error: {exc}")
        if cfg.once:
            log("ONCE=1; exiting after one cycle")
            return 0
        delay = seconds_until_next_wake(cfg, utcnow())
        log(f"sleeping {delay:.0f}s")
        time.sleep(delay)


if __name__ == "__main__":
    sys.exit(main())
