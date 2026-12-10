"""Rule-based strategies that can run a pod on paper.

Each strategy is one pure function: price history in, target weights (fractions of the pod's capital) out.  The live
fund and the backtest call the same function, so what was tested is what trades.

THE GATE (fixed before any result was looked at; see backtest.py):
  history from 2015; rules judged on 2021 onward only, trading one day after the signal, after trading, borrow
  and financing costs.
  PASS needs all of: out-of-sample Sharpe >= 0.5, out-of-sample max drawdown better than -25%, in-sample Sharpe > 0.
A strategy that fails cannot be switched on.
"""
from __future__ import annotations

import math
from datetime import datetime

GATE = {"split": "2021-01-01", "oos_sharpe": 0.5, "oos_mdd": -0.25, "is_sharpe": 0.0, "delay_days": 1,
        "cost_bps": {"EQ": 5, "ETF": 3, "CRYPTO": 10, "VOL": 10},          # charged on every dollar traded
        "borrow": {"EQ": .005, "ETF": .005, "CRYPTO": .05, "VOL": .05},     # yearly cost of holding a short
        "finance": .05}                                                    # yearly cost of longs above the pod's capital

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


PAIRS = [("XOM", "CVX"), ("JPM", "BAC"), ("MSFT", "AAPL"), ("GOOGL", "META"), ("WMT", "COST"), ("UNH", "LLY")]
PAIR_SYMS = [s for p in PAIRS for s in p]
LOWVOL_HEDGE = ["SPY", "QQQ", "IWM"]


def pairs(hist):
    """Six same-sector pairs.  When one stock gets expensive against its partner (60-day z-score of the price ratio),
    short it and buy the partner, up to 7% of capital a side at two standard deviations.  Dollar neutral."""
    w = {s: 0.0 for s in PAIR_SYMS}
    for a, b in PAIRS:
        if len(hist.get(a, [])) < 61 or len(hist.get(b, [])) < 61:
            continue
        r = [math.log(x / y) for x, y in zip(hist[a][-60:], hist[b][-60:])]
        m = sum(r) / 60
        sd = math.sqrt(sum((x - m) ** 2 for x in r) / 59)
        z = max(-2.0, min(2.0, (r[-1] - m) / sd)) if sd > 0 else 0.0
        w[a], w[b] = -z / 2 * .07, z / 2 * .07
    return w


def calm_vol(hist):
    """Collect the cost of market insurance only in calm markets: short the VIX futures fund (15% of capital) while
    the S&P 500 is above its 200-day average and the VIX fund is below its own 50-day average.  Otherwise flat."""
    spy, vx = hist.get("SPY", []), hist.get("VIXY", [])
    calm = len(spy) >= 201 and len(vx) >= 51 and spy[-1] > sum(spy[-200:]) / 200 and vx[-1] < sum(vx[-50:]) / 50
    return {"VIXY": -.15 if calm else 0.0}


def low_vol(hist):
    """Own the 8 calmest stocks (lowest 120-day volatility), 10% each, and short the three index funds 18% each,
    so most of the market's direction is hedged out."""
    ok = [s for s in STOCKS if len(hist.get(s, [])) >= 121]
    w = {s: 0.0 for s in STOCKS + LOWVOL_HEDGE}
    if len(ok) < 15 or any(s not in hist for s in LOWVOL_HEDGE):
        return w
    for s in sorted(ok, key=lambda s: _vol(hist[s], 120))[:8]:
        w[s] = .10
    for s in LOWVOL_HEDGE:
        w[s] = -.18
    return w


def simulate(strat, dates, close, cls, start="2015-01-02"):
    """Daily equity curve for one strategy on `close` (symbol -> list aligned to `dates`, None where missing).
    The rule reads prices up to a day's close and trades at the NEXT day's close.  Every dollar traded pays the
    GATE cost for its asset class; shorts pay borrow and longs above capital pay financing, daily."""
    weekly = strat["period"] == "weekly"
    eq, hold, out, last_key, pending = 1.0, {}, [], None, None
    for t in range(1, len(dates)):
        mv = {s: close[s][t] / close[s][t - 1] for s in hold if close[s][t] and close[s][t - 1]}
        eq += sum(hold[s] * (m - 1) for s, m in mv.items())
        hold = {s: hold[s] * m for s, m in mv.items()}
        eq -= (sum(-v * GATE["borrow"][cls[s]] for s, v in hold.items() if v < 0)
               + max(0.0, sum(v for v in hold.values() if v > 0) - eq) * GATE["finance"]) / 252
        if pending is not None:                                   # yesterday's decision is traded at today's close
            target = {s: w * eq for s, w in pending.items() if w and close[s][t]}
            eq -= sum(abs(target.get(s, 0.0) - hold.get(s, 0.0)) * GATE["cost_bps"][cls[s]] / 1e4 for s in set(target) | set(hold))
            hold, pending = target, None
        d = datetime.strptime(dates[t], "%Y-%m-%d")
        key = d.isocalendar()[:2] if weekly else (d.year, d.month)
        if dates[t] >= start and key != last_key:
            last_key = key
            hist = {}
            for s in strat["universe"]:
                h = [x for x in close[s][:t + 1] if x]
                if close[s][t] and len(h) > 1:
                    hist[s] = h[-260:]
            pending = strat["fn"](hist)
        if dates[t] >= start:
            out.append((dates[t], eq))
    return out


STRATEGIES = [
    dict(id="trend", pod="macro", name="Trend following", period="weekly", fn=trend, universe=TREND_UNIVERSE,
         rule="Each Monday-to-Friday week: hold stocks, bonds, gold, oil, the dollar and crypto only while each is above its "
              "200-day average, sized by inverse volatility. Anything in a downtrend is sold to cash."),
    dict(id="momentum", pod="quant", name="Stock momentum, market neutral", period="monthly", fn=momentum, universe=STOCKS,
         rule="Each month: buy the 5 stocks with the best 6-month return (ignoring the last month), short the 5 worst, "
              "equal dollars on each side."),
    dict(id="pairs", pod="quant", name="Pairs trading", period="weekly", fn=pairs, universe=PAIR_SYMS,
         rule="Each week, in six same-sector pairs (Exxon and Chevron, JPMorgan and Bank of America, and so on): short the "
              "stock that has run ahead of its partner and buy the partner, betting the gap closes."),
    dict(id="calm_vol", pod="vol", name="Calm-market volatility", period="weekly", fn=calm_vol, universe=["SPY", "VIXY"],
         rule="Each week: short the VIX futures fund with 15% of capital, but only while the S&P 500 is in an uptrend and "
              "volatility is falling. Flat otherwise. SPY is read for the signal and never traded."),
    dict(id="low_vol", pod="lse", name="Calm stocks, hedged", period="monthly", fn=low_vol, universe=STOCKS + LOWVOL_HEDGE,
         rule="Each month: own the 8 least volatile stocks and short the three index funds against them, so the bet is "
              "on calm stocks beating the market, not on the market rising."),
]
BY_ID = {s["id"]: s for s in STRATEGIES}
