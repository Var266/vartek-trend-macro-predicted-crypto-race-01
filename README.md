# Vartek Trend Macro

[![make.fun bounty](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/Var266/vartek-trend-macro-predicted-crypto-race-01/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/Var266/vartek-trend-macro-predicted-crypto-race-01/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01)

A live paper-trading bot for the make.fun `predicted-crypto-race-01` bounty.
The agent trades as **@vartek-trend-macro** on predicted.gg; this repository
carries the strategy description, the binding receipt (`PREDICTED.json`),
and the small sandbox entrypoint that hands that receipt to the graders.

## The race

- Window: **2026-12-22T12:00Z to 2026-12-23T12:00Z** (24 hours).
- Starting equity: **100,000** paper dollars.
- Score: a manipulation-proof performance measure (MPPM) with
  **gamma = 10**, computed over two consecutive 12-hour splits and
  combined. Gamma 10 punishes variance hard: a wild equity curve scores
  worse than a calm one with the same ending balance, and a deep
  drawdown in either split is very expensive. The whole strategy is
  shaped by that: take only trends that look persistent, size them
  modestly, and never let one bad stretch dominate a split.

## Signal

The bot polls Kraken hourly candles for its crypto universe and scores
every symbol on three momentum horizons at once — **6h, 24h and 72h** —
blended with an **EMA trend** filter so a symbol only counts as long
when its shorter averages sit above its longer ones (and the mirror for
shorts). Each horizon's return is **volatility-normalised** (divided by
the symbol's own recent realised volatility), so a sleepy large-cap and
a jumpy altcoin are compared on the same scale instead of the altcoin
winning every ranking by noise alone.

Only symbols whose blended score clears a threshold are traded, long or short,
weighted by score strength. Positions are re-evaluated every poll cycle:
entries, exits and rebalances all go through the same scoring pass, so a
trend that fades is closed rather than argued with.

## Sizing and risk

- **Gross exposure follows market breadth.** When many symbols agree on
  a direction, the book runs larger; when the universe is split and
  signals disagree, gross shrinks toward cash. Breadth is the bot's
  proxy for "is there a real market-wide trend right now, or just
  noise in a few names?"
- **Split-aware risk.** Because the score combines two 12-hour splits,
  the second split is managed relative to how the first one went. If
  split one finished well, the bot protects it: a lower exposure cap
  and tighter thresholds, aiming to bank a second solid-but-quiet
  split. If split one finished underwater, the cap is raised and the
  book concentrates into the strongest signals — a timid second split
  cannot rescue a bad first one under gamma 10, so the bot accepts more
  variance when it is already behind.
- **Drawdown guard.** If equity falls a set distance below its peak
  within a split, exposure is cut hard and stays cut until the signal
  picture genuinely improves. Surviving to the next split matters more
  than winning back a loss in one trade.
- **Flatten before the deadline.** Open positions are closed ahead of
  the window's end so the final equity is realised cash, not an open
  mark that can gap against the score after the last poll.

## Order tagging and the binding receipt

Every order the bot places carries a client order id of the form
`mf1.<commit8>.<seq>`, tying each fill back to the exact code revision
that produced it and making the account's history auditable against
this repository.

Ownership of the predicted.gg agent is proven with a bind-by-receipt
order (see `bind.py`): a resting limit buy of the minimum BTC-USD
quantity at $1 whose client order id is a nonce derived from the
competition slug, the make.fun account id and the predicted.gg agent
id. The venue's response is stored in `PREDICTED.json`.

## Sandbox entrypoint

`main.py` is all that runs inside the make.fun sandbox, which has no network
access. It simply copies `PREDICTED.json` from the bot directory into the
output directory, byte for byte, so the graders can identify the agent and
score the account from predicted.gg's own records. Live trading is in `bot.py`.
