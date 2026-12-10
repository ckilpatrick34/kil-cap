# Pod strategy backtests

Real daily prices from Yahoo, 2014-01-02 to 2026-12-09. Generated 2026-12-10.

**The pass mark, fixed before any result was seen:** judged only on 2021 onward. Each rule reads prices at one day's close and trades at the next day's close. Every dollar traded pays 3 to 10 basis points depending on the asset, shorts pay a yearly borrow fee (0.5% for stocks and funds, 5% for the VIX fund and crypto) and borrowed money costs 5% a year. A strategy passes with out-of-sample Sharpe of at least 0.5, max drawdown better than -25%, and a positive in-sample Sharpe. A strategy that fails cannot be switched on in the pod fund.

| Strategy | Period | Sharpe | Yearly return | Max drawdown | Volatility | Verdict |
|---|---|---:|---:|---:|---:|---|
| Trend following | 2015 to 2020 (rules could have been tuned here) | 1.30 | +10.3% | -13.9% | 7.8% | |
| Trend following | 2021 onward (the test) | 1.00 | +7.3% | -13.5% | 7.4% | **PASS** |
| Stock momentum, market neutral | 2015 to 2020 (rules could have been tuned here) | 0.89 | +13.5% | -20.9% | 15.5% | |
| Stock momentum, market neutral | 2021 onward (the test) | -0.03 | -1.6% | -25.8% | 15.2% | **FAIL** |
| Pairs trading | 2015 to 2020 (rules could have been tuned here) | 0.18 | +0.4% | -4.1% | 2.4% | |
| Pairs trading | 2021 onward (the test) | -0.35 | -1.2% | -11.5% | 3.4% | **FAIL** |
| Calm-market volatility | 2015 to 2020 (rules could have been tuned here) | 0.41 | +3.0% | -14.7% | 8.1% | |
| Calm-market volatility | 2021 onward (the test) | 0.47 | +3.3% | -12.7% | 7.6% | **FAIL** |
| Calm stocks, hedged | 2015 to 2020 (rules could have been tuned here) | 0.17 | +0.9% | -12.6% | 6.8% | |
| Calm stocks, hedged | 2021 onward (the test) | 0.36 | +2.9% | -19.0% | 9.0% | **FAIL** |
| S&P 500 (SPY), for scale | 2021 onward | 0.84 | +13.6% | -24.5% | 16.8% | |

## What these numbers do not show

- The stock list is today's large companies. Companies that failed or shrank are missing, which flatters any stock strategy.
- Fills are at the closing price. A real order moves the price a little; the flat cost only roughly covers that.
- 5 rules were each tested once, as first written. Nothing was tuned. Even so, test enough rules and one will pass by luck, so a pass is weaker evidence than it looks.
- A pass means the rule held up on years it was not designed on. It is not a forecast.
