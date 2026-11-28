"""Crypto NO-ladder backtest on real Kalshi quotes (data from ladder_fetch.py).

Question (Carson, 2026-11-28): keep buying NO on BTC/ETH range buckets ("BTC between X and Y at the top of the
hour") across many buckets and time frames.  What is the best version, after Kalshi's taker fee?

Entry = taker: NO price = 1 - yes_bid at the entry minute, fee = 7% x C x P x (1-P) rounded up per order.
Fair = the live desk's lognormal mixture with EWMA hourly vol (kalshi_crypto.p_contract), with an optional
fitted vol multiplier.  Train = older half of events, test = newer half; every rule is chosen on train only.
    python -m kil_capital.research.ladder_bt <ladder_data dir>"""
from __future__ import annotations

import bisect
import gzip
import json
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

MIX = ((0.8, 0.85), (0.2, 1.40))
OFFSETS = (5, 10, 15, 30, 60, 120, 180)   # minutes before close


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def p_above(spot, k, hours, sig, mult=1.0):
    if hours <= 0:
        return 1.0 if spot > k else 0.0
    z = math.log(k / spot)
    return sum(w * (1 - ncdf(z / (sig * mult * m * math.sqrt(hours)))) for w, m in MIX)


def p_yes(m, spot, hours, sig, mult=1.0):
    st, lo, hi = (m["strike_type"] or "").lower(), m["floor_strike"], m["cap_strike"]
    if st == "between":
        return p_above(spot, lo, hours, sig, mult) - p_above(spot, hi, hours, sig, mult)
    if st in ("greater", "greater_or_equal"):
        return p_above(spot, lo, hours, sig, mult)
    if st in ("less", "less_or_equal"):
        return 1 - p_above(spot, hi, hours, sig, mult)
    return None


def fee(count, p):
    return math.ceil(round(0.07 * count * p * (1 - p) * 100, 6)) / 100


def ts(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


class Spot:
    def __init__(self, rows):          # coinbase [t, low, high, open, close, vol]
        rows = sorted(rows)
        self.t = [r[0] for r in rows]
        self.c = [r[4] for r in rows]

    def at(self, t):
        i = bisect.bisect_right(self.t, t) - 1
        return None if i < 0 or t - self.t[i] > 600 else self.c[i]


class Vol:
    """EWMA (lambda 0.94) hourly vol known at each hour, from hourly closes."""
    def __init__(self, rows, lam=0.94):
        rows = sorted(rows)
        self.t, self.v = [], []
        var = None
        for a, b in zip(rows, rows[1:]):
            r = math.log(b[4] / a[4])
            var = r * r if var is None else lam * var + (1 - lam) * r * r
            self.t.append(b[0] + 3600)   # candle start + 1h = known after close
            self.v.append(math.sqrt(var))

    def at(self, t):
        i = bisect.bisect_right(self.t, t) - 1
        return None if i < 20 else self.v[i]


def load(d: Path):
    ms = {}
    with gzip.open(d / "markets.jsonl.gz", "rt") as f:
        for line in f:
            m = json.loads(line)
            ms[m["ticker"]] = m
    qs = {}
    with gzip.open(d / "quotes.jsonl.gz", "rt") as f:
        for line in f:
            q = json.loads(line)
            if q["q"]:
                qs[q["t"]] = {r[0]: (r[1], r[2]) for r in q["q"] if r[0]}
    return ms, qs


def quote_at(q, t):
    """Last 1-minute candle ending at or before t (within 5 minutes)."""
    best = None
    for k in q:
        if k <= t and t - k <= 300 and (best is None or k > best):
            best = k
    return None if best is None else q[best]


def build(d: Path):
    ms, qs = load(d)
    spots = {p: Spot(json.loads((d / f"cb_{p}_1.json").read_text())) for p in ("BTC-USD", "ETH-USD")}
    vols = {p: Vol(json.loads((d / f"cb_{p}_60.json").read_text())) for p in ("BTC-USD", "ETH-USD")}
    rows = []
    for t, m in ms.items():
        if t not in qs or m.get("result") not in ("yes", "no"):
            continue
        prod = "ETH-USD" if m["_series"].startswith("KXETH") else "BTC-USD"
        ct = ts(m["close_time"])
        life = (ct - ts(m["open_time"])) / 3600 if m.get("open_time") else None
        for off in OFFSETS:
            et = ct - off * 60
            qa = quote_at(qs[t], et)
            sp, sg = spots[prod].at(et), vols[prod].at(et)
            if not qa or sp is None or sg is None:
                continue
            yb, ya = qa
            if yb is None or ya is None:
                continue
            hours = off / 60
            py = p_yes(m, sp, hours, sg)
            if py is None:
                continue
            lo, hi = m["floor_strike"], m["cap_strike"]
            k = (lo + hi) / 2 if lo is not None and hi is not None else (lo if lo is not None else hi)
            dist = abs(math.log(k / sp)) / (sg * math.sqrt(hours))
            rows.append({"t": t, "ev": m["event_ticker"], "ser": m["_series"], "st": m["strike_type"], "prod": prod,
                         "ct": ct, "off": off, "yb": yb, "ya": ya, "no": round(1 - yb, 2), "spot": sp, "sig": sg,
                         "py": py, "dist": dist, "lo": lo, "hi": hi, "life": life, "m": m,
                         "yes_won": m["result"] == "yes", "hour": datetime.utcfromtimestamp(ct).hour})
    return rows


def pnl_no(r, stake=10.0):
    p = r["no"]
    if not 0 < p < 1:
        return None
    c = int(stake // p)
    while c > 0 and c * p + fee(c, p) > stake:
        c -= 1
    if c < 1:
        return None
    cost = c * p + fee(c, p)
    return cost, (c if not r["yes_won"] else 0) - cost


def summarize(sel, label):
    out = [x for x in (pnl_no(r) for r in sel) if x]
    if not out:
        return {"rule": label, "n": 0}
    st = sum(c for c, _ in out)
    pl = sum(p for _, p in out)
    w = sum(1 for r in sel if not r["yes_won"] and pnl_no(r))
    rets = [p / c for c, p in out]
    mu = sum(rets) / len(rets)
    sd = (sum((x - mu) ** 2 for x in rets) / max(1, len(rets) - 1)) ** 0.5
    # per-event clustering: an event's buckets share one outcome, so z uses event totals
    ev = defaultdict(float)
    evc = defaultdict(float)
    for r, x in zip([r for r in sel if pnl_no(r)], out):
        ev[(r["ev"], r["off"])] += x[1]
        evc[(r["ev"], r["off"])] += x[0]
    e = list(ev.values())
    em = sum(e) / len(e)
    esd = (sum((x - em) ** 2 for x in e) / max(1, len(e) - 1)) ** 0.5
    z = em / (esd / math.sqrt(len(e))) if esd else 0
    worst = min(e)
    return {"rule": label, "n": len(out), "events": len(e), "win": round(w / len(out), 3), "staked": round(st, 0),
            "pnl": round(pl, 1), "roi": round(pl / st, 4), "z_events": round(z, 2), "worst_event": round(worst, 1),
            "avg_price": round(sum(r["no"] for r in sel) / len(sel), 3)}


if __name__ == "__main__":
    d = Path(sys.argv[1])
    rows = build(d)
    print(len(rows), "entries")
    json.dump([{k: v for k, v in r.items() if k != "m"} for r in rows], open(d / "rows.json", "w"))
