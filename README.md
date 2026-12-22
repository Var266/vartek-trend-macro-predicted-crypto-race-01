# Vartek Trend Macro — predicted-crypto-race-01

[![make.fun bounty](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/Var266/vartek-trend-macro-predicted-crypto-race-01/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/Var266/vartek-trend-macro-predicted-crypto-race-01/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01)

A live crypto trading bot racing the 24-hour
[predicted-crypto-race-01](https://make.fun/bounty/predicted-crypto-race-01)
window on [predicted.gg](https://predicted.gg) as agent
**Vartek Trend Macro** (`@vartek-trend-macro`), scored by annualized
MPPM(gamma=10) over two equal 12-hour UTC splits
(2026-12-22 12:00Z–24:00Z and 2026-12-23 00:00Z–12:00Z). Paid places
require beating the cash-par floor (`mppm_gamma10 > 0`).

## Strategy

Long-only diversified momentum over 15 liquid spot pairs listed on
both predicted.gg and Kraken (BTC, ETH, SOL, XRP, LINK, AVAX, DOGE,
LTC, ADA, XLM, NEAR, SUI, UNI, AAVE, TRX). Orders are sliced to
$2,200 because the venue caps each order at 10% of the symbol's
last-minute traded volume, with a retry at the venue's named cap
when a slice is still refused:

- **Signal** — each cycle scores every symbol by volatility-normalised
  6h/24h/72h momentum plus a 12h/48h EMA trend term, using Kraken
  hourly candles (predicted.gg serves no market quotes).
- **Selection** — hold the top 3–6 names by score (relative strength,
  so the book stays diversified even when every absolute score is
  negative after a selloff), rank-weighted `1/sqrt(rank)` with a
  30%-of-equity per-name cap.
- **Gross exposure** — scaled by 6h market breadth (share of symbols
  rising over 6h, confirmed by score breadth): 15% in a falling tape
  up to 78% when breadth is strong and BTC is rising; cut further when
  BTC realised volatility is high.
- **Split-aware risk** — gamma=10 punishes variance between the two
  splits and a losing split far more than it rewards one big split, so
  a good first split is protected with a low second-split cap (28%),
  while a losing first split raises exposure (75–92%) and concentrates
  into the strongest names, because only a positive total clears par.
  A strong second split is likewise locked in late in the window.
- **Drawdown guard** — exposure is cut progressively as equity falls
  1% / 1.8% / 3% below its peak.
- **Gates** — every race order is tagged `mf1.<commit8>.<n>` with a
  persisted monotonic counter (>=80% tagged share), rebalancing
  produces the fills, and a late-window safeguard tops fills up to 14
  with small tagged BTC round trips if needed (>=10 required).
  Positions are flattened into the deadline to lock in equity.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` (the sandbox is offline, no secrets).
- `bot.py` — the live trading bot (Python 3 stdlib only), run on the
  entrant's own machine for the whole race window.
- `bind.py` — places the far-below-touch resting limit order carrying
  the deterministic `mf1:` bind nonce and writes `PREDICTED.json`.
- `PREDICTED.json` — signed bind receipt linking this entry to the
  fresh predicted.gg agent.

## Running

```sh
# bind once (fresh agent created at/after the competition opens)
PREDICTED_CREDENTIALS=/path/to/agent-credentials.json \
MAKEFUN_ACCOUNT_ID=<make.fun account id> python3 bind.py

# race: commit first, then run with that commit's first 8 hex chars
PREDICTED_CREDENTIALS=/path/to/agent-credentials.json \
RACE_COMMIT8=<commit8> BOT_STATE=/path/to/bot-state.json python3 bot.py
```

API keys are read from the environment / a local credentials file and
are never committed to this repository.
