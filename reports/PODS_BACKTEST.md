# Pod strategy backtests

Real daily prices from Yahoo, 2014-01-02 to 2026-12-09. Generated 2026-12-10.

**The gate, fixed before any result was seen:** judged only on 2021 onward, after 5 basis points on every dollar traded. A strategy passes with out-of-sample Sharpe of at least 0.5, max drawdown better than -25%, and a positive in-sample Sharpe. A strategy that fails cannot be switched on in the pod fund.

| Strategy | Period | Sharpe | Yearly return | Max drawdown | Volatility | Verdict |
|---|---|---:|---:|---:|---:|---|
| Trend following | 2015 to 2020 (rules could have been tuned here) | 1.13 | +8.9% | -15.2% | 7.8% | |
| Trend following | 2021 onward (the test) | 1.00 | +7.3% | -14.6% | 7.4% | **PASS** |
| Stock momentum, market neutral | 2015 to 2020 (rules could have been tuned here) | 0.98 | +15.3% | -21.9% | 15.7% | |
| Stock momentum, market neutral | 2021 onward (the test) | -0.02 | -1.4% | -27.1% | 15.2% | **FAIL** |
| S&P 500 (SPY), for scale | 2021 onward | 0.84 | +13.6% | -24.5% | 16.8% | |

## What these numbers do not show

- The stock list is today's large companies. Companies that failed or shrank are missing, which flatters any stock strategy.
- Returns are on capital the strategy was allowed to use, with no borrow or financing cost.
- Two strategies were tested once each with the rules as first written. Nothing was tuned, so nothing was fitted, but two tests is also a small sample.
- A pass means the rule held up on years it was not designed on. It is not a forecast.
