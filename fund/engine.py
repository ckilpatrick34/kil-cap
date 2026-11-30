"""Kil Capital Fund engine.

Computes today's target portfolio for a three-sleeve strategy and backtests exactly those rules.
RECOMMEND-ONLY: it reads public prices from Yahoo Finance and writes a JSON file. It never touches
a brokerage account and never places orders.

Sleeves (dollar weights of the account):
  core   35%  S&P 500 (SPY), always held.
  trend  35%  12 liquid ETFs across world stocks, bonds, metals, commodities and currencies.
              Each is held only while its 12-month return is positive, sized by inverse volatility.
              A sleeve slot whose asset is in a downtrend sits in T-bills (BIL).
  crypto 30%  The 5 most-traded of 10 large coins by 30-day dollar volume. Each holds 1/5 of the
              sleeve while its price is above its 90-day average; otherwise that share goes to gold
              (GLD) if gold's own 12-month trend is up, else T-bills.

Rebalancing: core and trend on the last trading day of each month; crypto every Friday.
Drawdown brake: when the strategy is 10% below its peak, every non-cash weight is halved (the rest
goes to BIL) until the drawdown recovers to within 5% of the peak.

Usage: python -m fund.engine --out site/fund/data.json
"""
from __future__ import annotations

import argparse
import json
import math
import warnings
from datetime import datetime, timezone

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

CORE = "SPY"
TREND = ["EFA", "EEM", "TLT", "IEF", "GLD", "SLV", "DBC", "USO", "DBA", "UUP", "FXE", "FXY"]
COINS = ["BTC-USD", "ETH-USD", "SOL-USD", "BNB-USD", "XRP-USD", "ADA-USD", "DOGE-USD", "AVAX-USD",
         "LINK-USD", "LTC-USD"]
GOLD, CASH = "GLD", "BIL"
SLEEVES = {"core": 0.35, "trend": 0.35, "crypto": 0.30}
CRYPTO_TOP, CRYPTO_MA, CRYPTO_MIN_HISTORY = 5, 90, 130
TREND_LOOKBACK, VOL_WINDOW = 252, 63
BRAKE_TRIGGER, BRAKE_RELEASE, BRAKE_CUT = -0.10, -0.05, 0.5
COST = {"etf": 0.0005, "crypto": 0.002}  # per unit of turnover, one way
BACKTEST_START = "2015-06-01"

NAMES = {
    "SPY": "S&P 500", "EFA": "Developed intl stocks", "EEM": "Emerging-market stocks",
    "TLT": "20+ yr Treasuries", "IEF": "7-10 yr Treasuries", "GLD": "Gold", "SLV": "Silver",
    "DBC": "Broad commodities", "USO": "Crude oil", "DBA": "Agriculture", "UUP": "US dollar",
    "FXE": "Euro", "FXY": "Japanese yen", "BIL": "T-bills (cash)",
}


def label(t: str) -> str:
    return t.replace("-USD", "") if t.endswith("-USD") else t


def download(start: str = "2006-01-01") -> tuple[pd.DataFrame, pd.DataFrame]:
    import yfinance as yf

    tickers = [CORE, *TREND, CASH, *COINS]
    raw = yf.download(tickers, start=start, auto_adjust=True, progress=False, threads=True)
    return raw["Close"], raw["Volume"]


def build(close: pd.DataFrame, volume: pd.DataFrame) -> dict:
    cal = close[CORE].dropna().index
    crypto_dv = (close[COINS] * volume[COINS]).rolling(30, min_periods=20).mean()
    px = close.reindex(cal).ffill()  # crypto trades daily; sample it on US trading days
    dv = crypto_dv.reindex(cal).ffill()
    ret = px.pct_change(fill_method=None).fillna(0.0)

    r12 = px / px.shift(TREND_LOOKBACK) - 1
    vol = ret.rolling(VOL_WINDOW).std() * math.sqrt(252)
    crypto_ma = px[COINS].rolling(CRYPTO_MA).mean()
    crypto_obs = px[COINS].notna().cumsum()

    def sleeve_targets(d: pd.Timestamp) -> tuple[dict, dict, list]:
        """Raw targets for one day, before the brake. Returns (trend weights, crypto weights, signal rows)."""
        rows = []
        tw: dict[str, float] = {}
        inv = {t: 1 / vol.at[d, t] for t in TREND if vol.at[d, t] > 0 and not np.isnan(r12.at[d, t])}
        tot = sum(inv.values())
        for t in TREND:
            share = inv.get(t, 0) / tot if tot else 0
            up = bool(r12.at[d, t] > 0) if t in inv else False
            if up:
                tw[t] = tw.get(t, 0) + share
            else:
                tw[CASH] = tw.get(CASH, 0) + share
            rows.append({"ticker": t, "name": NAMES[t], "sleeve": "trend",
                         "r12": _f(r12.at[d, t]), "vol": _f(vol.at[d, t]),
                         "signal": "UP" if up else "DOWN", "slot": _f(share)})
        cw: dict[str, float] = {}
        eligible = [c for c in COINS if crypto_obs.at[d, c] >= CRYPTO_MIN_HISTORY and not np.isnan(dv.at[d, c])]
        top = list(dv.loc[d, eligible].nlargest(CRYPTO_TOP).index)
        gold_up = bool(r12.at[d, GOLD] > 0)
        for c in top:
            up = bool(px.at[d, c] > crypto_ma.at[d, c])
            dest = c if up else (GOLD if gold_up else CASH)
            cw[dest] = cw.get(dest, 0) + 1 / len(top)
            rows.append({"ticker": label(c), "name": label(c), "sleeve": "crypto",
                         "r12": _f(r12.at[d, c]), "vol": _f(vol.at[d, c]),
                         "signal": "UP" if up else "DOWN", "slot": _f(1 / len(top)),
                         "vs_ma": _f(px.at[d, c] / crypto_ma.at[d, c] - 1)})
        if not top:
            cw[CASH] = 1.0
        return tw, cw, rows

    def combine(core: float, tw: dict, cw: dict) -> dict:
        w = {CORE: SLEEVES["core"] * core}
        for t, x in tw.items():
            w[t] = w.get(t, 0) + SLEEVES["trend"] * x
        for t, x in cw.items():
            w[t] = w.get(t, 0) + SLEEVES["crypto"] * x
        return w

    def apply_brake(w: dict, on: bool) -> dict:
        if not on:
            return dict(w)
        out = {t: (x if t == CASH else x * BRAKE_CUT) for t, x in w.items()}
        out[CASH] = out.get(CASH, 0) + (1 - sum(out.values()))
        return out

    # ---- backtest: walk forward day by day using only data known at each close ----
    days = cal[cal >= pd.Timestamp(BACKTEST_START)]
    month_end = set(pd.Series(cal, index=cal).groupby(cal.to_period("M")).last())
    held_t, held_c = None, None
    eq, peak, brake_on = 1.0, 1.0, False
    w_eff: dict[str, float] = {}
    curve, dd_curve, brake_days, trades_log = [], [], 0, []
    for i, d in enumerate(days):
        if i:  # earn today's return on yesterday's weights
            r = sum(x * ret.at[d, t] for t, x in w_eff.items())
            eq *= 1 + r
        peak = max(peak, eq)
        dd = eq / peak - 1
        was = brake_on
        if dd < BRAKE_TRIGGER:
            brake_on = True
        elif dd > BRAKE_RELEASE:
            brake_on = False
        tw, cw, _ = sleeve_targets(d)
        if held_t is None or d in month_end:
            held_t = tw
        if held_c is None or d.weekday() == 4 or d in month_end:
            held_c = cw
        new = apply_brake(combine(1.0, held_t, held_c), brake_on)
        cost = 0.0
        for t in set(new) | set(w_eff):
            turn = abs(new.get(t, 0) - w_eff.get(t, 0))
            cost += turn * (COST["crypto"] if t in COINS else COST["etf"])
        eq *= 1 - cost
        if cost > 0 and (d in month_end or d.weekday() == 4 or was != brake_on):
            trades_log.append(d)
        w_eff = new
        brake_days += brake_on
        curve.append((d, eq))
        dd_curve.append((d, eq / max(peak, eq) - 1))

    fund = pd.Series(dict(curve))
    spy = (1 + ret.loc[days, CORE]).cumprod()
    spy = spy / spy.iloc[0]
    rf = ret.loc[days, CASH]  # daily T-bill return = risk-free rate

    # ---- today ----
    today = days[-1]
    tw, cw, signals = sleeve_targets(today)
    is_month_end = _is_last_trading_day_of_month(today)
    is_friday = today.weekday() == 4
    target = apply_brake(combine(1.0, held_t, held_c), brake_on)
    fresh = apply_brake(combine(1.0, tw, cw), brake_on)
    if is_month_end:
        action, why = "REBALANCE", "Month-end: rebalance every sleeve to target."
    elif is_friday:
        action, why = "REBALANCE CRYPTO", "Friday: rebalance the crypto sleeve to its new signals."
    elif was != brake_on:
        action, why = "REBALANCE", ("Drawdown brake switched ON: halve risk." if brake_on
                                    else "Drawdown brake switched OFF: restore full risk.")
    else:
        action, why = "HOLD", "No scheduled trade today. Hold the targets below."
    show = fresh if action != "HOLD" else target
    if action == "REBALANCE CRYPTO":
        show = apply_brake(combine(1.0, held_t, cw), brake_on)

    last = {label(t): _f(px.at[today, t], 6) for t in [CORE, *TREND, CASH, *COINS]}
    targets = []
    for t, x in sorted(show.items(), key=lambda kv: -kv[1]):
        if x < 1e-6:
            continue
        sl = "core" if t == CORE else "crypto" if t in COINS else "cash" if t == CASH else "trend"
        if t == GOLD and GOLD not in held_t:
            sl = "crypto"
        targets.append({"ticker": label(t), "name": NAMES.get(t, label(t)), "sleeve": sl,
                        "weight": _f(x), "price": last[label(t)]})

    return {
        "fund": "Kil Capital Fund",
        "asof": today.strftime("%Y-%m-%d"),
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "action": action, "action_reason": why,
        "next_rebalance": _next_rebalance(today).strftime("%a %b %d"),
        "brake": {"on": brake_on, "drawdown": _f(dd_curve[-1][1]), "trigger": BRAKE_TRIGGER,
                  "release": BRAKE_RELEASE},
        "sleeves": SLEEVES,
        "targets": targets,
        "signals": signals,
        "prices": last,
        "stats": {"fund": _stats(fund, rf, spy), "spy": _stats(spy, rf, spy)},
        "stats_kind": "backtest",            # every number in stats is a historical simulation, not a track record
        "universe_bias": {"coins": [c.replace("-USD", "") for c in COINS], "chosen": "today (hindsight)"},
        "years": _years(fund, spy),
        "curve": _sample(fund, spy, dict(dd_curve)),
        "rules": __doc__.split("Usage:")[0].strip(),
        "caveats": [
            "Backtest from mid-2015, not live results. Crypto's 2015-2021 run is unlikely to repeat.",
            "Survivorship and hindsight bias: the crypto sleeve picks from 10 coins chosen today (" + ", ".join(
                c.replace("-USD", "") for c in COINS) + "). Coins that were large in earlier years and later "
            "collapsed or were delisted are not in the test, so the crypto sleeve's backtest is biased upward.",
            "Earlier research tested a futures trend sleeve; this ETF version is long-only and is what the backtest shows.",
            "Check that your broker offers each coin, and its fees, before trading.",
            "Research tool, not financial advice. It never places trades.",
        ],
    }


def _is_last_trading_day_of_month(d: pd.Timestamp) -> bool:
    nxt = d + pd.offsets.BDay(1)
    return nxt.month != d.month


def _next_rebalance(d: pd.Timestamp) -> pd.Timestamp:
    x = d + pd.offsets.BDay(1)
    while x.weekday() != 4 and not _is_last_trading_day_of_month(x):
        x += pd.offsets.BDay(1)
    return x


def _f(x, nd: int = 4):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, nd)


def _stats(eq: pd.Series, rf: pd.Series, bench: pd.Series) -> dict:
    """Standard fund metrics, annualised from daily returns, net of the T-bill rate.

    The series is sampled on US trading days (crypto is forward-filled onto that calendar, so a weekend's crypto
    move lands in Monday's return).  Annualisation therefore uses the series' own periods per calendar year
    (observations / elapsed years) instead of a hard-coded trading-day or calendar-day count, and CAGR uses
    elapsed calendar time.  Sharpe is mean excess return over the volatility of excess return."""
    r = eq.pct_change().dropna()
    rf = rf.reindex(r.index).fillna(0.0)
    b = bench.pct_change().reindex(r.index).fillna(0.0)
    ex = r - rf
    yrs = max((eq.index[-1] - eq.index[0]).days / 365.25, 1 / 365.25)
    ppy = len(r) / yrs                       # periods per year actually in the series
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1
    vol = r.std() * math.sqrt(ppy)
    down = ex[ex < 0]
    downside = math.sqrt((down ** 2).sum() / len(ex)) * math.sqrt(ppy)
    dd = eq / eq.cummax() - 1
    # longest stretch below a prior peak, in calendar days
    under, longest, start = dd < 0, 0, None
    for d, u in under.items():
        if u and start is None:
            start = d
        if not u and start is not None:
            longest, start = max(longest, (d - start).days), None
    if start is not None:
        longest = max(longest, (eq.index[-1] - start).days)
    m = eq.resample("ME").last().pct_change().dropna()
    beta = float(np.cov(r, b)[0, 1] / np.var(b, ddof=1)) if b.std() > 0 else 1.0
    alpha = (ex.mean() - beta * (b - rf).mean()) * ppy
    act = r - b
    te = act.std() * math.sqrt(ppy)
    ytd = eq[eq.index.year == eq.index[-1].year]
    prev = eq[eq.index.year < eq.index[-1].year]
    one_y = eq.iloc[-1] / eq[eq.index <= eq.index[-1] - pd.DateOffset(years=1)].iloc[-1] - 1
    return {"cagr": _f(cagr), "vol": _f(vol), "ratio": _f(cagr / vol),
            "sharpe": _f(ex.mean() / ex.std() * math.sqrt(ppy)) if ex.std() > 0 else None,
            "sortino": _f(ex.mean() * ppy / downside) if downside else None,
            "calmar": _f(cagr / abs(dd.min())) if dd.min() < 0 else None,
            "max_dd": _f(dd.min()), "dd_now": _f(dd.iloc[-1]), "dd_days": int(longest),
            "beta": _f(beta), "alpha": _f(alpha), "corr": _f(r.corr(b)),
            "info_ratio": _f(act.mean() * ppy / te) if te > 0 else None,
            "pos_months": _f((m > 0).mean()), "best_month": _f(m.max()), "worst_month": _f(m.min()),
            "var95": _f(np.percentile(r, 5)),
            "ytd": _f(ytd.iloc[-1] / (prev.iloc[-1] if len(prev) else ytd.iloc[0]) - 1),
            "one_year": _f(one_y), "growth_of_10k": _f(10000 * eq.iloc[-1] / eq.iloc[0], 0),
            "periods_per_year": _f(ppy, 1), "start": eq.index[0].strftime("%Y-%m-%d"),
            "end": eq.index[-1].strftime("%Y-%m-%d")}


def _years(fund: pd.Series, spy: pd.Series) -> list:
    out = []
    for y in sorted(set(fund.index.year)):
        f, s = fund[fund.index.year == y], spy[spy.index.year == y]
        fp, sp = fund[fund.index.year < y], spy[spy.index.year < y]
        out.append({"year": int(y),
                    "fund": _f(f.iloc[-1] / (fp.iloc[-1] if len(fp) else f.iloc[0]) - 1),
                    "spy": _f(s.iloc[-1] / (sp.iloc[-1] if len(sp) else s.iloc[0]) - 1)})
    return out


def _sample(fund: pd.Series, spy: pd.Series, dd: dict) -> list:
    keep = fund.index[::5].append(fund.index[-1:]).unique()
    return [{"d": d.strftime("%Y-%m-%d"), "fund": _f(fund[d]), "spy": _f(spy[d]), "dd": _f(dd[d])} for d in keep]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site/fund/data.json")
    a = ap.parse_args()
    close, volume = download()
    data = build(close, volume)
    with open(a.out, "w") as fh:
        json.dump(data, fh, separators=(",", ":"))
    s = data["stats"]["fund"]
    print(f"{data['asof']} {data['action']} | {s['cagr']:.1%}/yr maxDD {s['max_dd']:.1%} | "
          f"brake {'ON' if data['brake']['on'] else 'off'} | wrote {a.out}")


if __name__ == "__main__":
    main()
