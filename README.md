# BTC Race 4H — core-hold + timed micro-churn bot

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/Vins1206/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/Vins1206/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A BTC paper-trading bot for the [make.fun BTC Race 4H](https://make.fun/bounty/btc-race-4h-20261201-1000) ($100, top 50 paid): it trades Coinbase Wrapped BTC (cbBTC) against USDC, one 1-minute bar at a time, starting from $1,000 of paper money. No network, no real money, pure Python 3.13 standard library.

## What it does

The 1-minute tape is noise-dominated: on the dev window 1-minute returns have a ~7.5 bps standard deviation while a full-size round trip costs ~26–40 bps, so every fast trend signal we backtested lost money to whipsaw and buy-and-hold made +$25.32. This bot therefore keeps most of its money in a long core and pays as little as possible for the activity the guardrail requires:

- **Core (85% of equity):** buys CBBTC on the first tradable bar and holds. It only exits on a crash guard — a 45-bar return at or below −250 bps sells everything; it re-enters at 85% once the 45-bar return recovers to −50 bps or better. On the dev window the guard never fired (worst 45-bar return was −161 bps).
- **Churn ($120 slices):** a satellite slice cycles every 20 bars to clear the 20-trade guardrail — 24 fills per 240 bars in the official local grade. Buys are dip-timed (6-bar return ≤ −5 bps inside a 4-bar window, forced at the deadline) and sells bounce-timed (6-bar return ≥ +5 bps inside a 4-bar window, forced at the deadline). $120 is the smallest size with a safe margin over the $100 minimum notional.
- **Pace insurance:** if the filled-trade pace ever falls behind one trade per 10 bars, the bot buys a slice immediately, so a stuck cycle cannot strand the trade count.

## Results (official local grade, kit `grade-local`, dev window)

| Metric | Value |
|---|---|
| Net PnL (dev) | **+$9.73** — passes the dev gate (>$0) |
| Trades | **144** (24 per 240-bar block — passes the ≥20 guardrail) |
| Max drawdown | **3.44%** (guardrail ≤25%) |
| Net PnL at 2× fees | +$2.06 |
| Determinism | Two executions reproduced byte for byte, 0 rejected orders |

Per 240-bar block (race-window proxy): PnLs −$6.22, −$4.68, −$2.08, +$4.53, +$13.68, +$4.50 (mean +$1.62). House baselines on the same window: buy-and-hold +$25.32 (1 trade, fails the guardrail), ema-cross −$74.32 (56 trades, fails the dev gate).

## How to run

```bash
python3 -P -s main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

`main.py` is the whole strategy; `vendor/makefun_bars.py` is a byte-identical copy of the kit's Python SDK shim. Every decision comes from the bars and fills in the batches (integer closes, integer bps thresholds) — no clock, no environment, no randomness, no network.

## License

MIT — see [LICENSE](LICENSE).
