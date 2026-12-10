"""Rule-based strategies that can run a pod on paper.

Each strategy is one pure function: price history in, target weights (fractions of the pod's capital) out.  The live
fund and the backtest call the same function, so what was tested is what trades.

THE GATE (fixed before any result was looked at; see backtest.py):
  history from 2015; rules judged on 2021 onward only, after trading costs.
  PASS needs all of: out-of-sample Sharpe >= 0.5, out-of-sample max drawdown better than -25%, in-sample Sharpe > 0.
A strategy that fails cannot be switched on.
"""
from __future__ import annotations

import math

GATE = {"split": "2021-01-01", "oos_sharpe": 0.5, "oos_mdd": -0.25, "is_sharpe": 0.0, "cost_bps": 5}

TREND_UNIVERSE = ["SPY", "QQQ", "IWM", "TLT", "HYG", "GLD", "USO", "UUP", "BTC", "ETH"]
STOCKS = ["AAPL", "MSFT", "NVDA", "AMD", "CRM", "GOOGL", "META", "NFLX", "AMZN", "TSLA", "HD", "NKE", "JPM", "GS", "BAC",
          "XOM", "CVX", "OXY", "UNH", "LLY", "PFE", "CAT", "BA", "GE", "WMT", "COST", "KO"]


def _vol(h, n=60):
    r = [h[i] / h[i - 1] - 1 for i in range(len(h) - n, len(h))]
    m = sum(r) / n
    return math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))


def trend(hist):
    """Hold each market only while it is above its 200-day average, sized by inverse volatility.
    Total exposure is capped at 100% of capital, each market at 30% and each crypto at 10%; the rest is cash."""
    up = [s for s in TREND_UNIVERSE if len(hist.get(s, [])) >= 201 and hist[s][-1] > sum(hist[s][-200:]) / 200]
    inv = {s: 1 / v for s in up if (v := _vol(hist[s])) > 0}
    tot = sum(inv.values())
    w = {s: min(inv[s] / tot, .10 if s in ("BTC", "ETH") else .30) for s in inv} if tot else {}
    return {s: w.get(s, 0.0) for s in TREND_UNIVERSE}


def momentum(hist):
    """Stocks, market neutral: long the 5 with the best 6-month return (skipping the last month), short the 5 with the
    worst, 10% of capital each."""
    ok = [s for s in STOCKS if len(hist.get(s, [])) >= 127]
    if len(ok) < 15:
        return {s: 0.0 for s in STOCKS}
    rank = sorted(ok, key=lambda s: hist[s][-22] / hist[s][-127])
    w = {s: 0.0 for s in STOCKS}
    for s in rank[-5:]:
        w[s] = .10
    for s in rank[:5]:
        w[s] = -.10
    return w


STRATEGIES = [
    dict(id="trend", pod="macro", name="Trend following", period="weekly", fn=trend, universe=TREND_UNIVERSE,
         rule="Each Monday-to-Friday week: hold stocks, bonds, gold, oil, the dollar and crypto only while each is above its "
              "200-day average, sized by inverse volatility. Anything in a downtrend is sold to cash."),
    dict(id="momentum", pod="quant", name="Stock momentum, market neutral", period="monthly", fn=momentum, universe=STOCKS,
         rule="Each month: buy the 5 stocks with the best 6-month return (ignoring the last month), short the 5 worst, "
              "equal dollars on each side."),
]
BY_ID = {s["id"]: s for s in STRATEGIES}
