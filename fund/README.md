# Kil Capital Fund

A daily portfolio instruction page at **`/fund/`** on this repo's GitHub Pages site.

**Recommend-only.** It reads public prices from Yahoo Finance. It never connects to a brokerage, holds no
keys and places no orders. You make every trade yourself.

## What it tells you each day

- **HOLD** or **REBALANCE** (month-end: everything; Friday: the crypto sleeve; or when the brake flips).
- The target weight for every holding, with last prices.
- **Your trades:** type your cash and holdings into the page. They are saved only in your browser, and
  the page lists the exact buys and sells (sells first). If you enter nothing, nothing about you is used.

## The strategy

| Sleeve | Weight | Rule |
|---|---|---|
| Core | 35% | S&P 500 (SPY), always held |
| Trend | 35% | 12 ETFs (world stocks, bonds, metals, commodities, currencies). Held while the 12-month return is positive, sized by inverse volatility. Otherwise T-bills (BIL). |
| Crypto | 30% | Top 5 of 10 large coins by 30-day dollar volume, each held while above its 90-day average. Otherwise gold if gold is trending up, else T-bills. |
| Brake | — | At 10% below the peak, every risk position is halved until the drawdown is back within 5%. |

The page shows a backtest from mid-2015 of exactly these rules, with trading costs. It is not a live
track record. Crypto's 2015-2021 run did much of the work and is unlikely to repeat.

## How it runs

- `fund/engine.py`: downloads prices, computes targets and the backtest, writes `data.json`.
- `.github/workflows/fund-daily.yml`: runs the engine at 22:17 UTC on weekdays and force-pushes the file to the
  `fund-data` branch (that branch only ever holds the latest file).
- `.github/workflows/dashboard.yml`: copies that file into `site/fund/` each time it republishes the site.

Run it locally: `pip install -r fund/requirements.txt && python -m fund.engine --out site/fund/data.json`,
then serve `site/` (`python -m http.server -d site`) and open `/fund/`.
