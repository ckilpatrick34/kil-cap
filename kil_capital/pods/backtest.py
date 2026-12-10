"""Backtest the pod strategies on long real history and apply the gate in strategies.py.

    python -m kil_capital.pods.backtest

Writes kil_capital/pods/backtest_results.json (read by the live fund: a strategy that did not pass cannot be switched
on) and reports/PODS_BACKTEST.md.  Honest limits: the stock list is today's large companies, so a stock strategy is
tested on survivors; prices are dividend-adjusted closes; costs are a flat charge per dollar traded.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

from .engine import U
from .strategies import GATE, STRATEGIES

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "backtest_results.json"


def download(syms, start="2014-01-01"):
    import yfinance as yf
    tick = {U[s][0]: s for s in syms}
    c = yf.download(list(tick), start=start, auto_adjust=True, progress=False, threads=True)["Close"].rename(columns=tick)
    days = c["SPY"].dropna().index
    c = c.ffill().reindex(days)
    return [d.strftime("%Y-%m-%d") for d in days], {s: [None if x != x else float(x) for x in c[s]] for s in syms}


def simulate(strat, dates, close, start="2015-01-02"):
    """Daily equity curve.  Holdings drift with prices between rebalances; each rebalance pays GATE cost on dollars traded."""
    weekly, cost = strat["period"] == "weekly", GATE["cost_bps"] / 1e4
    eq, hold, out, last_key = 1.0, {}, [], None
    for t in range(1, len(dates)):
        day_ret = sum(v * (close[s][t] / close[s][t - 1] - 1) for s, v in hold.items() if close[s][t] and close[s][t - 1])
        hold = {s: v * (close[s][t] / close[s][t - 1]) for s, v in hold.items() if close[s][t] and close[s][t - 1]}
        eq += day_ret
        d = datetime.strptime(dates[t], "%Y-%m-%d")
        key = d.isocalendar()[:2] if weekly else (d.year, d.month)
        if dates[t] >= start and key != last_key:                 # first trading day of the week / month, at the close
            last_key = key
            hist = {}
            for s in strat["universe"]:
                h = [x for x in close[s][:t + 1] if x]
                if len(h) == sum(1 for x in close[s][:t + 1] if x) and close[s][t]:
                    hist[s] = h[-260:]
            target = {s: w * eq for s, w in strat["fn"](hist).items() if s in hist}
            traded = sum(abs(target.get(s, 0.0) - hold.get(s, 0.0)) for s in set(target) | set(hold))
            eq -= traded * cost
            hold = {s: v for s, v in target.items() if v}
        if dates[t] >= start:
            out.append((dates[t], eq))
    return out


def stats(curve):
    if len(curve) < 30:
        return {"days": len(curve), "sharpe": 0.0, "cagr": 0.0, "mdd": 0.0, "vol": 0.0}
    r = [curve[i][1] / curve[i - 1][1] - 1 for i in range(1, len(curve))]
    m = sum(r) / len(r)
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1))
    pk, mdd = 0.0, 0.0
    for _, e in curve:
        pk = max(pk, e)
        mdd = min(mdd, e / pk - 1)
    yrs = len(r) / 252
    return {"days": len(r), "sharpe": m / sd * math.sqrt(252) if sd else 0.0, "cagr": (curve[-1][1] / curve[0][1]) ** (1 / yrs) - 1,
            "mdd": mdd, "vol": sd * math.sqrt(252)}


def judge(curve):
    ins = [x for x in curve if x[0] < GATE["split"]]
    oos = [x for x in curve if x[0] >= GATE["split"]]
    a, b = stats(ins), stats(oos)
    passed = b["sharpe"] >= GATE["oos_sharpe"] and b["mdd"] > GATE["oos_mdd"] and a["sharpe"] > GATE["is_sharpe"]
    return {"in_sample": a, "out_of_sample": b, "passed": bool(passed)}


def main():  # pragma: no cover - needs the network
    syms = sorted({s for st in STRATEGIES for s in st["universe"]} | {"SPY"})
    dates, close = download(syms)
    res = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "from": dates[0], "to": dates[-1], "gate": GATE, "strategies": {}}
    for st in STRATEGIES:
        res["strategies"][st["id"]] = judge(simulate(st, dates, close))
    spy = [(d, c) for d, c in zip(dates, close["SPY"]) if d >= "2015-01-02"]
    res["spy"] = {"in_sample": stats([x for x in spy if x[0] < GATE["split"]]), "out_of_sample": stats([x for x in spy if x[0] >= GATE["split"]])}
    RESULTS.write_text(json.dumps(res, indent=1))
    f = lambda x: f"{x['sharpe']:.2f} | {x['cagr']:+.1%} | {x['mdd']:.1%} | {x['vol']:.1%}"
    L = ["# Pod strategy backtests", "", f"Real daily prices from Yahoo, {res['from']} to {res['to']}. Generated {res['generated']}.", "",
         f"**The gate, fixed before any result was seen:** judged only on {GATE['split'][:4]} onward, after {GATE['cost_bps']} basis points on every dollar traded. "
         f"A strategy passes with out-of-sample Sharpe of at least {GATE['oos_sharpe']}, max drawdown better than {GATE['oos_mdd']:.0%}, and a positive in-sample Sharpe. "
         "A strategy that fails cannot be switched on in the pod fund.", "",
         "| Strategy | Period | Sharpe | Yearly return | Max drawdown | Volatility | Verdict |", "|---|---|---:|---:|---:|---:|---|"]
    for st in STRATEGIES:
        r = res["strategies"][st["id"]]
        L.append(f"| {st['name']} | 2015 to 2020 (rules could have been tuned here) | {f(r['in_sample'])} | |")
        L.append(f"| {st['name']} | {GATE['split'][:4]} onward (the test) | {f(r['out_of_sample'])} | **{'PASS' if r['passed'] else 'FAIL'}** |")
    L.append(f"| S&P 500 (SPY), for scale | {GATE['split'][:4]} onward | {f(res['spy']['out_of_sample'])} | |")
    L += ["", "## What these numbers do not show", "",
          "- The stock list is today's large companies. Companies that failed or shrank are missing, which flatters any stock strategy.",
          "- Returns are on capital the strategy was allowed to use, with no borrow or financing cost.",
          "- Two strategies were tested once each with the rules as first written. Nothing was tuned, so nothing was fitted, but two tests is also a small sample.",
          "- A pass means the rule held up on years it was not designed on. It is not a forecast.", ""]
    out = HERE.parent.parent / "reports" / "PODS_BACKTEST.md"
    out.write_text("\n".join(L))
    print("\n".join(L))


if __name__ == "__main__":  # pragma: no cover
    main()
