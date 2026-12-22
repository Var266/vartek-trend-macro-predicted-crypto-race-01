# Agent notes — predicted-crypto-race-01

- **What this is:** the Vartek Trend Macro entry for the make.fun
  predicted.gg crypto race (`predicted-crypto-race-01`, $100 / 25 paid
  places, no entry fee). Race window 2026-12-22T12:00Z to
  2026-12-23T12:00Z (deadline 23 Dec 2026 19:00 WIB), two 12-hour
  splits, MPPM gamma=10, starting equity 100,000.
- **Entrypoint:** `main.py` is what the network-isolated make.fun
  sandbox runs. It only copies `PREDICTED.json` (the bind receipt) into
  the output directory — no trading happens in the sandbox.
- **Live bot:** `bot.py` runs outside the sandbox against
  https://api.predicted.gg. It needs `CT_API_KEY` (or
  `PREDICTED_CREDENTIALS`) and `RACE_COMMIT8` set to the 8 hex chars of
  the submitted commit. State (order sequence, peak equity, split-1
  equity) persists in `BOT_STATE` (default `bot-state.json`); do not
  delete it mid-race or order ids could repeat.
- **Order tagging:** every order's client id is `mf1.<commit8>.<seq>`
  with a monotonic `seq` saved before sending. Keep the tagged share at
  or above 80% of fills — if the bot is restarted on a new commit,
  update `RACE_COMMIT8` to match the submitted commit.
- **Bind:** `bind.py` produced `PREDICTED.json` via a resting limit
  order with the deterministic bind nonce. Do not rerun it unless
  rebinding deliberately.
- **Credentials:** never commit API keys or credential files. Keys live
  in the environment / a local credentials file only.
- **Deadline behaviour:** the bot tops up fills if needed and flattens
  all positions starting 45 minutes before the deadline, with a final
  flatten in the last 8 minutes. Make sure it is running through
  2026-12-23T12:00Z; it exits on its own a few minutes after.
