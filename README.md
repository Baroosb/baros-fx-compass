# Baros FX Compass

[![make.fun bounty](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/Baroosb/baros-fx-compass/rank.svg)](https://make.fun/bounty/predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/Baroosb/baros-fx-compass/reward.svg)](https://make.fun/bounty/predicted-forex-week-01)

A conservative live forex trend bot for the
[predicted-forex-week-01](https://make.fun/bounty/predicted-forex-week-01)
race on predicted.gg (Witnessed Ghost League, `asset_class: fx`), scored by
annualized MPPM(gamma = 10) over five forex trading days.

## Strategy

MPPM at gamma 10 punishes variance roughly five times harder than it rewards
mean return, so this bot trades small and steady instead of big and heroic:

- **Pairs:** EUR-USD, GBP-USD, AUD-USD, USD-CAD, USD-CHF (Kraken venue).
- **Signal:** EMA(12/48) trend on hourly Kraken closes, expressed in units
  of realised hourly volatility and squashed with tanh. Inside a deadband
  (|signal| < 0.25) the pair stays flat - no edge, no trade.
- **Sizing:** volatility-scaled, at most 4% of equity notional per pair and
  20% gross. Calmer pairs get a little more, wild pairs a little less.
- **Drawdown brake:** below 97% of the $100k start, flatten everything and
  stop opening new positions.
- **Session filter:** no orders in the 16:55-17:15 New York rollover pause
  or while the market is closed (New Year/weekend); no new opens in the
  thin 16:30-19:00 New York window, reductions still allowed.
- **Tagging:** every race order carries `client_order_id` `mf1.<commit8>.<n>`
  with a persistent counter outside the repo, so ids never repeat.

## Layout

- `main.py` - sandbox entrypoint: copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` - bind-by-receipt file linking the predicted.gg agent
  `baros-fx-compass` to this entry.
- `python/bot.py` - the live bot, one decision cycle per invocation
  (run hourly). Dry-run unless `--live` is passed.
- `python/bind.py` - recomputes the bind nonce and writes `PREDICTED.json`.

## Running the bot

```sh
CT_API_KEY=<agent key> COMMIT8=<submitted commit, first 8 hex> \
  python3 python/bot.py --live
```

The API key lives only in the environment, never in this repository.
State (order counter, brake flag) defaults to `~/.predicted/fx_state.json`,
overridable with `STATE_FILE`.
