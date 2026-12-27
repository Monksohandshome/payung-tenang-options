# Payung Tenang Options

[![make.fun](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/Monksohandshome/payung-tenang-options/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/Monksohandshome/payung-tenang-options/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01)

Live options paper-trading bot for **predicted-options-all-week-01**
on predicted.gg, scored by annualized MPPM(gamma=10) over five NYSE
sessions.

## Strategy

Gamma=10 taxes variance hard, so the bot only ever buys options:
defined risk equals the premium paid, there is no naked short and no
liquidation path, and total premium at risk stays near 1.5% of equity.

- Deribit BTC/ETH USDC options expiring 29JAN27, near-ATM strike from
  the live index, quoted from Deribit's public ticker. Legs with a
  spread over 5% of mid or |delta| outside 0.25-0.58 are skipped.
- Direction from the 24h index trend: calls up, puts down, a half-size
  straddle on a flat tape. Entries scale in hourly tranches of about
  0.11% of equity per leg, capped at 0.45% premium per leg and 1.6%
  across the book.
- One US listed leg: a single SPY ATM call (15JAN27) bought inside a
  regular NYSE session, putting the window on the NYSE trading-day
  grid the scorer annualizes with.
- Exits: take profit +45% of premium, stop -35%; -1.5% equity
  drawdown flattens and halts entries 24h; flat inside the final 6h.

Every race order carries `client_order_id = mf1.<commit8>.<n>` and
`asset_class = "option"`. `PREDICTED.json` binds the fresh predicted.gg
agent to this entry by signed receipt; the sandbox entrypoint
`main.py` copies it to `/output/PREDICTED.json`.

## Run

```bash
# bind once (writes ../PREDICTED.json)
cd python && CT_API_KEY=<redacted> MAKEFUN_ACCOUNT_ID=... \
  PREDICTED_AGENT_ID=... PREDICTED_AGENT_HANDLE=... python3 bind.py

# one pass (cron-friendly; DRY_RUN=1 prints orders only)
CT_API_KEY=<redacted> RACE_COMMIT8=<commit8> python3 python/bot.py
```

Stdlib only, no keys in the repo. Paper trading only.
