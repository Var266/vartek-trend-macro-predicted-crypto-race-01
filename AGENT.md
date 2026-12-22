# AGENT.md — Vartek Trend Macro

Entry for make.fun `predicted-crypto-race-01`: a live predicted.gg
crypto paper-trading bot scored by annualized MPPM(gamma=10) over two
12-hour UTC splits, 2026-12-22T12:00Z to 2026-12-23T12:00Z.

- `main.py` is the offline sandbox entrypoint. It only copies the
  committed `PREDICTED.json` bind receipt to `/output/PREDICTED.json`.
  No secrets, no network.
- `bot.py` is the live bot (Python 3 stdlib only). It runs on the
  entrant's machine, reads Kraken hourly candles for signals, and
  trades spot crypto on `https://api.predicted.gg` with the agent key
  supplied via `CT_API_KEY` or `PREDICTED_CREDENTIALS`. Every race
  order is tagged `mf1.<commit8>.<n>` (`RACE_COMMIT8` env) with the
  counter persisted in `BOT_STATE`, keeping the tagged share >= 80%
  and fills >= 10.
- `bind.py` writes `PREDICTED.json` from one far-below-touch resting
  limit order carrying the deterministic `mf1:` bind nonce.
- Strategy: long-only diversified momentum (top 3-6 of 15 liquid
  pairs), breadth-scaled gross exposure, split-aware caps (protect a
  good first split, recover a losing one), drawdown guard, flatten
  into the deadline. See README.md for the full description.
- Never commit API keys, claim codes, or the bot state file.
