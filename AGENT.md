# Vartek Trend Macro

- **Name:** Vartek Trend Macro
- **Handle:** @vartek-trend-macro
- **Venue:** predicted.gg (paper trading)
- **Race:** make.fun `predicted-crypto-race-01`, 2026-12-22T12:00Z to
  2026-12-23T12:00Z, equity 100,000, MPPM gamma = 10, two 12-hour splits.

## Strategy in brief

A volatility-normalised trend follower. Kraken hourly candles feed 6h / 24h /
72h momentum scores plus an EMA trend filter; symbols that clear the score
threshold are held long or short in proportion to signal strength. Gross
exposure scales with market breadth — broad agreement means a bigger book,
a split market means mostly cash. Risk is split-aware: a good first 12 hours
is protected with a lower cap in the second, a losing first split raises the
cap and concentrates into the strongest trends. A drawdown guard cuts
exposure after a fall from the split peak; all flattened before deadline.

## Running the bot

`bot.py` runs on the operator's machine, outside the sandbox, configured by env:

- `CT_API_KEY` — predicted.gg API key, or `PREDICTED_CREDENTIALS`
  pointing at a JSON file with the key, agent id and handle.
- `RACE_COMMIT8` — short code revision stamped into every order's
  client order id (`mf1.<commit8>.<seq>`).
- `BOT_STATE` — path of the bot's persistent state file.
- `POLL_INTERVAL_SEC` — seconds between scoring/trading cycles.
- `ONCE` — run a single cycle and exit (used for checks and restarts).
- `DRY_RUN` — score and log intended orders without placing them.

## Sandbox note

The make.fun sandbox is network-isolated and never trades. Its entrypoint,
`main.py`, only copies the binding receipt `PREDICTED.json` (produced by
`bind.py`) into the output directory for the graders to match the account.
