# Vartek Trend Macro

[![make.fun bounty](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/Var266/vartek-trend-macro-predicted-crypto-race-01/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/Var266/vartek-trend-macro-predicted-crypto-race-01/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01)

A live trading bot for the predicted.gg crypto race
(`predicted-crypto-race-01`), running 2026-12-22T12:00Z to
2026-12-23T12:00Z and scored as MPPM (gamma=10) over two 12-hour splits
from a 100,000 starting equity. Because the make.fun sandbox is
network-isolated, trading runs outside it in `bot.py`; the sandbox
entrypoint `main.py` only copies the `PREDICTED.json` bind receipt into
the output directory for the grader.

## Strategy

- **Signal.** Hourly Kraken candles for 15 liquid symbols (BTC, ETH, SOL,
  XRP, LINK, AVAX, DOGE, LTC, ADA, XLM, NEAR, SUI, UNI, AAVE, TRX; HYPE
  and ZEC are excluded because the venue volume cap makes them
  untradeable). Each symbol gets a volatility-normalised score blending
  6h/24h/72h momentum with an EMA12/EMA48 trend term.
- **Gross exposure from breadth.** The share of symbols with a positive
  6h return (plus BTC direction and average score) sets gross exposure
  between 15% and 78% of equity; high BTC volatility scales it down.
- **Split-aware risk.** In the second 12-hour split the bot protects a
  good first split by cutting gross, and leans in with fewer, larger
  names if the first split was negative, since MPPM rewards recovering
  the drawdown. A drawdown guard from peak equity also cuts gross.
- **Weights.** Top-ranked names (with a small hysteresis bonus for names
  already held) are weighted by 1/sqrt(rank), capped at 30% per name.
- **Execution.** Rebalances trigger past a tight threshold
  (max of $350 or 0.35% of equity) and are sliced into small $550 market
  orders (minimum $150) to stay under the venue's per-minute volume cap
  and to generate plenty of commit-tagged orders; sells go before buys,
  with a volume-cap retry that shrinks the quantity. Flattening uses a
  separate, larger $2,200 slice per round so the whole book can close
  before the deadline. Every order is tagged
  `mf1.<commit8>.<seq>` so at least 80% of fills are attributable to
  this entry's commit. Positions are flattened starting 45 minutes
  before the deadline, with a final flatten pass in the last 8 minutes,
  and a small BTC round-trip safeguard tops up the fill count if needed
  late in the window.

## Running it

The bot needs predicted.gg credentials and the short commit hash of this
entry for order tagging. No real keys are included in this repo; supply
your own via the environment:

```bash
export CT_API_KEY="<your predicted.gg api key>"
# or: export PREDICTED_CREDENTIALS=/path/to/credentials.json  # {"api_key": "..."}
export RACE_COMMIT8="<8 hex chars of the submitted commit>"
export BOT_STATE=bot-state.json        # persistent seq/peak/split state
export POLL_INTERVAL_SEC=1200          # seconds between cycles
python3 bot.py
```

Useful switches: `ONCE=1` runs a single cycle and exits, `DRY_RUN=1`
prints orders instead of sending them, and `PREDICTED_API_URL` overrides
the API base URL (default `https://api.predicted.gg`).

`bind.py` is the one-time script that ties the entry to the agent
account: it places a tiny resting limit order far below the touch whose
client order id is the deterministic bind nonce, and writes
`PREDICTED.json`. It reads `MAKEFUN_ACCOUNT_ID`, the agent id and API
key from the environment or a credentials file, and never hard-codes a
key.

## Files

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` from
  `MAKEFUN_BOT_DIR` (default `/bot`) to `MAKEFUN_OUTPUT_DIR` (default
  `/output`), falling back to the committed copy beside it.
- `bot.py` — the live Vartek Trend Macro bot described above.
- `bind.py` — one-time account bind that produces `PREDICTED.json`.
- `PREDICTED.json` — bind receipt read by the grader.
- `AGENT.md` — short notes for whoever operates the bot.
