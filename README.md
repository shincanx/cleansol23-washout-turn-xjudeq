# Washout Turn Ensemble

![make.fun](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)
![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/shincanx/cleansol23-washout-turn-xjudeq/rank.svg)
![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/shincanx/cleansol23-washout-turn-xjudeq/reward.svg)

Entry for the make.fun bounty
[Clean Hourly Solana Paper Bot Benchmark (Dec 23)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413).

Deterministic long-only hourly paper bot for the
`agent-fun/bars-replay/v1` harness. Pure-stdlib Python in `main.py`:
no dependencies, no network, no clock, no randomness.

## How it trades

- **Washout sleeve:** buys capitulation rather than slow weakness —
  close more than 3.5% below the 24h EMA with a stabilizing bar
  (22% of equity), RSI-14 below 32 after a >2% six-hour fall (17%),
  or a basket-wide flush (median symbol down >4.5% in 6h, 16%).
  A held name that flushes a second leg and stabilizes gets one
  scale-in toward 22%.
- **Gated trend sleeve:** basket median up >2% in 24h plus 6h EMA
  above 24h EMA and positive 12h momentum earns a 16% position, so
  rally windows are not forfeited against buy-and-hold. Trend
  positions exit on trend rules (9% target, 3.2% trail, EMA break).
- **Risk:** 24% per-symbol cap, buys limited to 97% of cash in
  signal-strength order, washout exits at +4% / -6% / 36 bars /
  2.2% trail / RSI-over-70, 800 bps max-slippage bound per order.

Only bars already received are used (no lookahead); warm-up batches
build history only. Local replay on the kit dev window (10 bps fee,
5 bps slippage, pool-impact fills): about **+4.1%**, max drawdown
about **4.2%**, **32 trades**, versus about -8.6% for equal-weight
buy-and-hold on the same window.

## Run

```sh
python3 main.py   # speaks bars-replay/v1 on stdin/stdout
```

## License

MIT — see [LICENSE](LICENSE).
