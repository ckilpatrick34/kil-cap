# Kil Capital Terminal

A local Kalshi research terminal for Carson. It runs only on your Mac at `http://127.0.0.1:8000` (set
`KIL_PORT` to change it). Nothing listens on the network and there is no cloud part.

**It only recommends bets.** It never connects to your Kalshi account, holds no API keys, and has no code
that places, amends or cancels orders. It reads Kalshi's free public market data, ESPN scores and schedules,
and weather. The autopilot trades **paper money only** and is always OFF when the app starts.

## Run it

Double-click `start.command`. It finds Python 3.12+, makes `.venv`, installs `requirements.txt`, starts the
server and opens the browser. Or: `python -m kil_capital.api.app`.

## What you see

- **Game picks** (NFL, NBA, NHL, college football and basketball): winner, spread and total markets. Each pick
  shows our fair price, the edge after Kalshi's fee, a confidence grade, ROI, the Kelly stake and the expected
  profit. Picks are **ranked by expected profit in dollars**.
- **Crypto desk**: volatility-based fair prices on Kalshi crypto contracts, plus the trend-following lab.
- **Live markets**: the most-traded Kalshi markets; click one for its order book.
- **Paper portfolio / Autopilot**: a $1,000 pretend balance with live P&L. Buys fill at the ask, sells at the
  bid, with the taker fee.
- **Track record**: every pick is logged before the game at the price we'd have paid, then graded when Kalshi
  settles it, with closing-line value.
- Mississippi State is hard-blocked everywhere (Michigan State and Missouri State are allowed).

## How a pick is priced

1. **Our own ratings** from this season's results only (ridge/Massey margins, offence/defence for totals),
   recent games weighted more, with rest, injuries and weather adjustments. Sportsbook lines are _not_ used
   to build these.
2. **Blend** with the de-vigged sportsbook line, which is sharp; `w_model` per league sets how much we trust
   ourselves.
3. **Shrink** toward reality: once a league × market × edge bucket has graded picks, its fair price is pulled
   toward what that bucket actually hit.
4. **Gates**: edge after fee ≥ minimum (more for pro leagues, spreads and totals), model and book agree, price
   between 15¢ and 92¢, game not started.

## Sizing: built for max profit

- Quarter-Kelly on the fee-inclusive cost: `f = (fair − cost) / (1 − cost)`, stake = `0.25 × f × equity`,
  capped by the autopilot's max per trade. Full Kelly is too aggressive when fair prices carry model error.
- Times a **segment multiplier** from `data/segments.json`, built from Big Vin's graded history plus our own:
  ROI per league × market × edge bucket × favourite/underdog, shrunk toward 0 (150 pseudo-picks). A segment
  with shrunk ROI ≤ −3% is skipped; others get 0.5× to 1.5×.
- Expected profit = contracts × (fair − cost). ROI = (fair − cost) / cost.

## Self-learning loop (nightly, after 4 AM Central)

`kil_capital/sports/learn.py` retrains every league on settled games and **only promotes a new model if it
beats the current one on games it never saw**:

- Predictions are walk-forward: each week's games are predicted from ratings fitted only on earlier games.
- Candidate settings (home edge, recency half-life, ridge strength) are tuned on an earlier window.
- Champion and challenger are compared on the last 21 days, which tuning never touched. The challenger wins
  only if it lowers log loss by 0.002+ on 40+ games. Sigmas and the model-vs-book blend weight are then
  re-fitted on those unseen games.
- Champions are saved in `data/model_params.json`; every run is logged in `data/learn_log.json`.
  `GET /api/learn` shows both plus the segment table.

## Big Vin: learn from its wins, explain its losses (run on your Mac)

```
python -m kil_capital.research.bigvin data/bigvin
```

Reads Big Vin's cached history, writes `data/bigvin_picks.json` (folded into the segment table each night) and
`reports/BIG_VIN_LEARNING.md`: results by league, bet type, edge size, favourite/underdog, price band, line
movement and confidence rank; the main reasons it loses; and the **60% win-rate search**. That search picks
segments on the first 70% of picks and judges them on the last 30%, showing win rate **and** ROI, because a
70% winner at 80¢ still loses money. A segment counts only if it holds 60%+ and is profitable out of sample.

## Deep model: more data, judged on unseen seasons

```
python -m kil_capital.research.deep --league nfl
```

Downloads nflverse's public file of every NFL game since 1999 (closing spread and total, rest, roof,
weather, starting QBs), compresses each team's history into point-in-time features (Elo, fast/slow
form, points for/against, how often it beat the closing line, QB changes), and trains gradient-boosted
and ridge models on the *market's error*. Each season is predicted by a model trained only on earlier
seasons; bet thresholds are chosen on 2006-2015 and only reported on 2016 onward. A model is promoted
only if it beats the closing line's error on those unseen seasons and is profitable at -110. Results:
`reports/DEEP_NFL.md`, `data/deep_models.json`, and `GET /api/learn`.

## Backtests

```
source .venv/bin/activate
python -m kil_capital.backtest.fetch --days 365     # rebuild the cache (MSU markets dropped)
python -m kil_capital.backtest.run                  # reports/<id>.json + .md and SUMMARY.md
```

## Tests

```
python -m pytest
```

Covers recommend-only (no order, kill or go-live routes, no venue), the MSU blocklist both ways, paper math and
autopilot limits, the API security guards (token, host and origin checks), the hash-chained audit, fees, the
models, the track record, the deep model (no leakage, no edge invented against an efficient market), the learning loop (no peeking, promotion only on unseen games), Kelly sizing and the
segment table, and the Big Vin column mapping.

## Layout

```
kil_capital/
  config.py               settings, RiskLimits (tighten-only at runtime)
  core/   paper.py        paper book + autopilot (off at start)
          blocklist.py    hard Mississippi State block (no off switch)
          ledger.py       SQLite ledger + append-only hash-chained audit
          risk.py money.py orders.py desks.py   limits, fees, types (used by paper + backtests)
  venue/  public.py       read-only public Kalshi API (2 req/s, cached, backoff)
  sports/ ratings.py model.py slate.py track.py   game model, pricing, picks, track record
          learn.py        nightly retrain, champion/challenger on unseen games
          segments.py     segment table, Kelly sizing, 60% search
  crypto/                 crypto desk and trend lab
  research/bigvin.py      Big Vin loss analysis and learning
          history.py features.py deep.py   multi-season data, point-in-time features, walk-forward models
  strategies/ backtest/   research strategies and the backtester
  api/    app.py terminal.py   FastAPI app + background loops
  web/                    dashboard (no build step)
tests/
start.command
```

## Research scanners & paper trackers (Scanners tab)

Both run inside `python -m kil_capital.publish` on every dashboard build, throttle themselves, never raise, and
never place orders or read keys. Their state lives in the persisted data dir (the `state` branch in Actions).

- **CBB Alt-Spread Lag — `PAPER`** (`kil_capital/research/cbb_alt_paper.py`, every 30 min): prices each
  `KXNCAAMBSPREAD` strike off the DraftKings spread (ESPN) with a frozen Student-t (df 17.67, scale 10.27) and logs a
  $10 paper bet when the edge after Kalshi's taker fee is 5¢+ with $10+ at the ask. Strikes within 6 pts of the DK
  line are `HIGH-PRIORITY`. Grades on Kalshi settlement; CLV vs the last pre-tip mid. Pass bar: 200+ graded, ROI > 0,
  CLV > 0. Ledger: `data/cbb_alt_paper.json` (seeded from `kil_capital/research/seed/`).
- **NFL 15+ mph Wind Unders — `SCANNER`** (`kil_capital/research/nfl_wind.py`, hourly): kickoff wind for every
  open-air game in the next 7 days (Open-Meteo, NWS fallback) with the Kalshi `KXNFLTOTAL` Under nearest the DK
  total: ask/bid, after-fee breakeven and top-of-book depth. State: `data/nfl_wind.json`.

## Pod fund (`/pods`): a multi-pod paper fund on real prices

Open **http://127.0.0.1:8000/pods** (or the "Pod fund" link in the Terminal). It runs Kil Capital the way a
multi-manager fund is run, with $10M of **paper money** marked to real prices.

**Paper only.** Like the rest of the Terminal it connects to no brokerage, holds no keys and sends no orders.
Prices are read from Yahoo Finance (they may be delayed); fills are modelled as the last price plus a spread and a
market-impact cost.

- **Pods:** six trading pods (principal book, fundamental long/short, event, macro, quant, volatility), each with its
  own capital and limits. The Kalshi paper book from the Paper book tab shows as a seventh, read-only pod.
- **Pre-trade checks, on the server:** restricted list, pod status, single-name limit, pod gross and net, pod value at
  risk, firm gross, liquidity, and limit-price sanity. A failed check blocks the order and is written to the
  pre-clearance log and the hash-chained audit.
- **Stops:** a pod 5% below its high-water mark has every limit halved; at 10% it is locked to risk-reducing orders
  until the principal reinstates it.
- **Risk:** historical value at risk from the last 250 real trading days, sector and factor exposure, six stress
  scenarios, concentration and days-to-exit. Non-market factor loadings and the scenarios are hand-set estimates.
- **Idea pipeline, performance (alpha vs beta), compliance (restricted list, inside-information log) and the gates
  a record must pass before real money.**
- **Market hours:** stock and ETF orders fill only in the regular New York session (and only while SPY is actually
  printing, so holidays read as closed). An order sent after the close is queued and fills at the next open's price.
  Crypto trades at any hour.
- **Carry:** each new day charges shorts an assumed 0.5% a year to borrow and longs above a pod's capital an assumed
  5% a year to finance (`BORROW`, `FINANCE` in `engine.py`).
- **Fitted beta:** market beta per symbol is the slope of its daily returns on SPY's over the last 250 trading days.
- **Pitch results:** trades loaded from a pitch are tracked against it, so each pitch shows its own P&L. Closed
  pitches feed a scorecard by conviction level, and Performance shows a monthly returns table.
- **Sealed record:** each finished day is hashed together with the day before it, so an edited NAV breaks the chain.
  Performance shows whether the record verifies and the latest seal.
- **Correlation:** Risk shows pairwise correlation of the largest positions and flags pairs that act as one bet.
- **Lessons:** a traded pitch cannot be closed without a one-line lesson, which is kept with it.
- **Daily report:** the Daily report tab shows the end-of-day note; a copy is saved to `data/pod_reports/` once a day
  after the 4pm close. While the Terminal runs, the book is re-marked every minute even with the page closed.

See `docs/PATH_TO_A_REAL_FUND.md` for the sourced checklist from paper fund to a fund that takes outside money.
- **Strategies.** Rules that run a pod without you placing each order (the Strategies page). Each rule is one
  function used by both the backtest and the live fund. `python -m kil_capital.pods.backtest` tests them on real
  prices since 2015 against a pass mark fixed in advance and writes [`reports/PODS_BACKTEST.md`](reports/PODS_BACKTEST.md).
  A rule that failed cannot be switched on. A rule that passed stays off until you switch it on, then rebalances
  its pod once a week or month while the stock market is open, and every order it sends goes through the same
  pre-trade checks as yours. Five rules have been tested; only trend following passed (it runs Global macro).
  The backtest trades one day after each signal and charges trading costs, borrow on shorts and interest on
  borrowed money. Once a rule is on, the page compares the pod's live result with what the tested rule says the
  same days should have returned.
- **Runs without you.** The `pods-daily` workflow runs `python -m kil_capital.pods.daily` four times each trading
  day: it marks the book, lets switched-on rules rebalance, and saves the book and the day's report to the
  `pods-data` branch. That cloud book is the official paper record. Which rules it switches on is set in
  [`kil_capital/pods/cloud.json`](kil_capital/pods/cloud.json). The book you open at `/pods` on your own machine
  is a separate practice book.
- **Capital by rule.** After 20 trading days of record, each pod's capital is scaled between half and one and a
  half times its starting amount by its Sharpe ratio, and halved again if it is locked. The cloud book applies
  this monthly; the Pods page shows the numbers and has a button to apply it.
- **Alerts.** When a stop is hit, an order is blocked or the price feed fails, the cloud run opens a GitHub
  issue, which GitHub sends to your phone and email. Each alert is sent once.

Code: `kil_capital/pods/engine.py` (book, checks, risk), `kil_capital/pods/routes.py` (HTTP), `kil_capital/web/pods.html`
(page). State: `data/pods.json`. Tests: `tests/test_pods.py`.

## 15-minute commodity and FX paper runner (`kil_capital/gauss15m`)

A forward paper test of a live-volatility taker on Kalshi's 15-minute up/down markets (gold, silver, oil, copper,
platinum, palladium and six currency pairs). It places no orders and holds no account.

- **Settlement:** every one of these markets settles on Pyth: YES if the Pyth 1-minute close at the end of the window
  is at or above the Pyth price at the start. One strike per window.
- **Rule:** enter 5 to 14.5 minutes before the close, only when the ask is 45 to 80 cents, the spread is 3 cents or
  less, and the model's probability beats the ask plus Kalshi's taker fee by at least 3 cents. One entry per window.
- **Guards:** no entry in the first 90 seconds, on a price older than 2 seconds, for 90 seconds after the process was
  paused for more than 30, on weekends, in the daily 5-6pm New York break, or inside a listed release window.
- **Size:** quarter-Kelly on a calibrated edge (calibration starts at 0.5), capped at 20% of bankroll, $3 and 5 contracts.

```bash
python -m kil_capital.gauss15m.paper --check            # prove both feeds answer
python -m kil_capital.gauss15m.paper --db data/gauss15m.sqlite
python -m kil_capital.gauss15m.grade --db data/gauss15m.sqlite
```

Pyth's price endpoint needs access that the build session did not have: set `PYTH_URL` and, if required, `PYTH_TOKEN`,
and run `--check` first. The Pyth response parsing has not been checked against a live reply.
