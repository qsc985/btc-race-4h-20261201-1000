[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/qsc985/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/qsc985/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

# Ladder-Trend Scalper — BTC scalp race (btc-race-4h-20261201-1000)

A Python 3.13 bot (`main.py`, standard library only) that trades cbBTC/USDC
on 1-minute bars under the `agent-fun/bars-replay/v1` protocol, starting from
$1,000 paper USDC.

## Strategy

1-minute returns on this pool are tiny (std ~7.5 bps) while a full-size round
trip costs ~26 bps in fees, slippage and price impact, so short-horizon
scalping cannot clear costs on its own. The bot is built around multi-hour
trend rides, with small dip scalps layered on top to keep it trading
through quiet stretches:

- **Core trend ride** — enter on a confirmed uptrend (EMA-12 above EMA-48
  and 60-bar return above +15 bps) or on a sharp 5-minute dip (r5 ≤ −15 bps)
  outside a waterfall (120-bar return above −120 bps). Dip entries are
  regime-agnostic: on the dev window dips bounce even while the trend is
  down. Scale in $100 at a time over 10 bars, up to the full $1,000: small
  fills pay almost no price impact (~1.4 bps at $100 vs ~11 bps at
  $1,000), and a full-size ride is 10 buys + 2 take-profit sells + 8
  scale-out sells, so even one smooth trend ride nearly clears the race's
  20-trade bar — every 240-bar block of the dev window makes at least
  23 trades.
- **Partial take-profit** — once a ride is +60 bps above its average fill,
  sell 2 tranches and keep riding the rest.
- **Core exit** — ride until the fast EMA crosses back below the slow EMA
  while the 60-bar return has turned negative (a pullback alone does not
  shake it out), then scale out $100 at a time; a hard stop at −110 bps
  from the average fill dumps the whole position at once.
- **Dip scalps** — while flat, buy $100 on a 5-minute dip of 8+ bps and
  exit at +15 bps, −12 bps, or after 8 bars, keeping the bot active
  between trends.

Every order is at least $100 notional. No randomness, no wall clock, no
network, no files: all state is in-memory and every decision is a pure
function of the bars seen so far, so two runs on the same data produce
identical replies. The protocol shim under `vendor/` is a byte-for-byte copy
of the kit's `sdk/makefun_bars.py`.

## Local grade (offline simulation on the dev window)

- Net PnL **+$13.18** on the frozen 24h dev window (1,440 bars)
- **175 trades**, max drawdown **2.21%** — comfortably above the $0 dev gate
  and far inside the 25% guardrail
- 0 rejected orders; the two grade executions reproduce the action log
  byte for byte (deterministic)

Run the official grade with:

```
node cli/makefun.mjs grade-local --kit <kit-dir> --bot . --worktree --driver process
```

(Python 3.13 is required for the driver process.)

## License

MIT — see [LICENSE](LICENSE).
