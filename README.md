# Harbor Crypto Drift

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/jinan86/predicted-crypto-week-harbor/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/jinan86/predicted-crypto-week-harbor/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

A conservative live spot-crypto bot for the make.fun competition
**predicted-crypto-week-02** ("Race a live crypto bot, spot or perps, on
predicted.gg for a week", $250 across the top 50). It paper-trades spot
coins on [predicted.gg](https://predicted.gg) from 2026-12-28T21:54Z to
2027-01-04T21:54Z and is scored by annualized MPPM(gamma = 10), which
rewards steady risk-adjusted return and punishes variance hard. Paid
places must beat the cash-par floor (MPPM > 0), so the design goal is a
small, diversified, slow basket — not a lottery ticket. No leverage, no
perpetuals, no shorts: a liquidation would score at the floor, and spot
coins cannot be liquidated.

## Strategy

- **Basket**: BTC-USD 9%, ETH-USD 6%, SOL-USD 4%, XRP-USD 3% of equity at
  full scale — about 22% gross exposure at most, the rest stays cash.
- **Trend scale per coin** (0.35–1.0): daily closes from Kraken's public
  API; price versus its 7-day mean plus 3-day momentum. A clear downtrend
  cuts a coin to roughly a third of target instead of exiting entirely,
  so the basket keeps some exposure to beat cash par.
- **Seeding**: two slices at least 6 hours apart (50% then 100% of
  trend-scaled target), so entry timing risk is spread.
- **Rebalance**: no more often than every 20 hours, only when a coin has
  drifted at least $25 from target; if everything is inside the band, one
  small maintenance top-up/trim keeps the tape alive toward the
  >= 10 window-fills gate.
- **Risk rails**: per-order cap 12% of equity (race rule is 25%),
  per-position stop-loss at -8% from tracked entry, daily-loss halt at
  -2.5% equity (trim half, no buys for the rest of the UTC day), and a
  full flatten after 2027-01-04T19:00Z so the final split is cash.
- **Tagging**: every race order carries `client_order_id`
  `mf1.<commit8>.<n>` with a persistent monotonic counter in the state
  file. Instrument `min_qty` / `qty_increment` are refreshed live from
  `/v1/instruments?asset_class=crypto` and quantities are floored to the
  increment.

## Files

- `main.py` — sandbox entrypoint. Validates `PREDICTED.json` (bind nonce
  shape, signed receipt, 16,384-byte limit) and copies it byte-identically
  to `/output/PREDICTED.json`. Offline, stdlib only, no secrets.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the fresh
  predicted.gg agent **Harbor Crypto Drift** via one far-below-touch
  resting BTC-USD limit buy at $1 carrying the deterministic
  `mf1:<base32>` nonce. It never fills.
- `bind.py` — the helper that computed the nonce and placed that resting
  order. Refuses to place a second bind if `PREDICTED.json` exists.
- `bot.py` — the live bot, run on the entrant's own machine. Stdlib only.
  Dry-run by default; it only sends orders with `BOT_LIVE=1`.

## Running the bot

```sh
export CT_API_KEY=...            # predicted.gg agent key, never committed
export RACE_COMMIT8=<first 8 hex of the submitted commit>
export BOT_STATE=/abs/path/bot_state.json
BOT_LIVE=1 BOT_ONCE=1 python3 bot.py   # one cycle (cron hourly)
```

Without `BOT_LIVE=1` the bot prints the orders it would place and sends
nothing. Paper trading only — no real funds, deposits, or signing.
