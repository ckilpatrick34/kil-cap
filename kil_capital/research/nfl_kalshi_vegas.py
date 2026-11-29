"""Kalshi NFL (game / spread / total) vs Vegas closing lines, 2026 season. Recommend-only research.
usage: nfl_kalshi_vegas.py <nflverse games.csv> <football_data dir>
Vegas fair prob: closing line + empirical (result - line) residuals from 2006-2025 (keeps key numbers 3/7/10).
Kalshi price: hourly candle at kickoff - H hours. Buy YES at ask, NO at 1-bid, Kalshi taker fee. Train weeks<=8, test 9+."""
import csv, gzip, json, math, sys, collections, bisect
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

G = list(csv.DictReader(open(sys.argv[1])))
D = sys.argv[2]
FIX = {"JAC": "JAX", "LAR": "LA", "WSH": "WAS"}
fee = lambda p, C=10: math.ceil(0.07 * C * p * (1 - p) * 100 - 1e-9) / 100 / C  # per contract, 10-contract order

hist = [r for r in G if r["season"].isdigit() and 2006 <= int(r["season"]) <= 2025 and r["result"] and r["spread_line"]]
RM = sorted(float(r["result"]) - float(r["spread_line"]) for r in hist)   # home margin residual
RT = sorted(float(r["total"]) - float(r["total_line"]) for r in hist)
def p_gt(res, mu, s):  # P(mu + resid > s)
    return 1 - bisect.bisect_right(res, s - mu) / len(res)

games = {}
for r in G:
    if r["season"] != "2026" or not r["home_score"]: continue
    ko = datetime.fromisoformat(f"{r['gameday']}T{r['gametime']}").replace(tzinfo=ZoneInfo("America/New_York")).timestamp()
    games[(r["gameday"], r["away_team"], r["home_team"])] = dict(r, ko=ko)
def find(ev):
    d = datetime.strptime(ev[:7], "%y%b%d").date()
    teams = ev[7:]
    for (gd, a, h), g in games.items():
        if abs((datetime.fromisoformat(gd).date() - d).days) > 1: continue
        for i in range(2, 5):
            A, H = FIX.get(teams[:i], teams[:i]), FIX.get(teams[i:], teams[i:])
            if (A, H) == (a, h): return g, teams[:i], teams[i:]
    return None, None, None
NAME = {}
C = {}
for l in gzip.open(f"{D}/candles.jsonl.gz", "rt"):
    c = json.loads(l); C[c["t"]] = c["c"]

rows, miss = [], collections.Counter()
for l in gzip.open(f"{D}/markets.jsonl.gz", "rt"):
    m = json.loads(l)
    if not m["_series"].startswith("KXNFL") or m["result"] not in ("yes", "no"): continue
    ev = m["event_ticker"].split("-")[1]
    g, ka, kh = find(ev)
    if not g: miss[ev] += 1; continue
    mu, tl = float(g["spread_line"]), float(g["total_line"])
    side = m["ticker"].split("-")[-1]
    s = m["_series"]
    if s == "KXNFLGAME":
        ha, aa = int(g["home_moneyline"]), int(g["away_moneyline"])
        imp = lambda o: 100 / (o + 100) if o > 0 else -o / (-o + 100)
        ph = imp(ha) / (imp(ha) + imp(aa))
        home = side.startswith(kh)
        pv = ph if home else 1 - ph; strike = None; teamline = mu if home else -mu
    elif s == "KXNFLSPREAD":
        home = side.rstrip("0123456789") == kh
        strike = m["floor_strike"]; teamline = mu if home else -mu
        pv = p_gt([x if home else -x for x in RM] if home else sorted(-x for x in RM), teamline, strike)
    else:
        strike = m["floor_strike"]; teamline = tl; home = None
        pv = p_gt(RT, tl, strike)
    y = m["result"] == "yes"
    cs = C.get(m["ticker"]) or []
    for H in (1, 3, 6, 24, 72):
        t0 = g["ko"] - H * 3600
        snap = [c for c in cs if c[0] and c[0] <= t0 and c[1] is not None and c[2] is not None]
        if not snap: continue
        _, b, a, *_ = snap[-1]
        if not (0 < b <= a < 1) or a - b > 0.06: continue
        rows.append(dict(s=s[5:], wk=int(g["week"]), gid=g["game_id"], H=H, b=b, a=a, mid=(a + b) / 2, pv=pv, y=y,
                         strike=strike, line=teamline, total=tl, fav=(teamline > 0) if s != "KXNFLTOTAL" else None,
                         wind=g["wind"], div=g["div_game"]))
print("rows", len(rows), "games", len({r['gid'] for r in rows}), "unmatched events", len(miss), list(miss)[:8])

def trade(r, side):  # returns pnl per $1 contract
    if side == "yes": c = r["a"]; return (1 if r["y"] else 0) - c - fee(c)
    c = 1 - r["b"]; return (0 if r["y"] else 1) - c - fee(c)
def stat(sel):
    by = collections.defaultdict(float); n = 0; w = 0; cost = 0
    for r, side in sel:
        p = trade(r, side); by[r["gid"]] += p; n += 1; w += p > 0
        cost += r["a"] if side == "yes" else 1 - r["b"]
    if not n: return "n=0"
    v = list(by.values()); k = len(v); mean = sum(v) / k
    sd = math.sqrt(sum((x - mean) ** 2 for x in v) / max(k - 1, 1)) or 1e-9
    return f"n={n:5d} g={k:3d} win={w/n:5.1%} pnl/ct={sum(v)/n*100:+5.1f}c roi={sum(v)/cost:+6.1%} z={mean/sd*math.sqrt(k):+5.2f}"
def split(name, f):
    tr = [(r, s) for r in rows for s in ("yes", "no") if r["wk"] <= 8 and f(r, s)]
    te = [(r, s) for r in rows for s in ("yes", "no") if r["wk"] > 8 and f(r, s)]
    print(f"{name:46s} TRAIN {stat(tr)}\n{'':46s} TEST  {stat(te)}")

ev = lambda r, s: (r["pv"] - r["a"] - fee(r["a"])) if s == "yes" else ((1 - r["pv"]) - (1 - r["b"]) - fee(1 - r["b"]))
print("\n== Vegas-gap rule: buy the side where Vegas fair > Kalshi cost + fee + T ==")
for ser in ("GAME", "SPREAD", "TOTAL"):
    for H in (1, 6, 24):
        for T in (0.0, 0.03, 0.06):
            split(f"{ser} H-{H}h gap>{T:.2f}", lambda r, s: r["s"] == ser and r["H"] == H and ev(r, s) > T)
print("\n== Where Kalshi lost (calibration): outcome rate minus mid, H-6h ==")
def calib(name, f):
    for part, wf in (("train", lambda w: w <= 8), ("test", lambda w: w > 8)):
        R = [r for r in rows if r["H"] == 6 and wf(r["wk"]) and f(r)]
        if len(R) < 30: continue
        o = sum(r["y"] for r in R) / len(R); m = sum(r["mid"] for r in R) / len(R); v = sum(r["pv"] for r in R) / len(R)
        print(f"  {name:40s} {part:5s} n={len(R):4d} yes={o:5.1%} kalshi={m:5.1%} vegas={v:5.1%} k-err={o-m:+5.1%}")
for ser in ("GAME", "SPREAD", "TOTAL"):
    for lo, hi in ((0.01, .1), (.1, .25), (.25, .5), (.5, .75), (.75, .9), (.9, .99)):
        calib(f"{ser} mid {lo:.2f}-{hi:.2f}", lambda r: r["s"] == ser and lo <= r["mid"] < hi)
for nm, f in (("SPREAD fav side", lambda r: r["s"] == "SPREAD" and r["fav"]), ("SPREAD dog side", lambda r: r["s"] == "SPREAD" and not r["fav"]),
              ("SPREAD strike<=3.5 (key 3)", lambda r: r["s"] == "SPREAD" and r["strike"] <= 3.5),
              ("SPREAD strike 6.5-7.5 (key 7)", lambda r: r["s"] == "SPREAD" and 6.5 <= r["strike"] <= 7.5),
              ("SPREAD strike near line +-1.5", lambda r: r["s"] == "SPREAD" and abs(r["strike"] - r["line"]) <= 1.5),
              ("SPREAD strike far >7 from line", lambda r: r["s"] == "SPREAD" and abs(r["strike"] - r["line"]) > 7),
              ("TOTAL line<42", lambda r: r["s"] == "TOTAL" and r["total"] < 42), ("TOTAL line>=48", lambda r: r["s"] == "TOTAL" and r["total"] >= 48),
              ("TOTAL strike above line", lambda r: r["s"] == "TOTAL" and r["strike"] > r["total"]),
              ("TOTAL strike below line", lambda r: r["s"] == "TOTAL" and r["strike"] < r["total"]),
              ("GAME favorite", lambda r: r["s"] == "GAME" and r["fav"]), ("GAME underdog", lambda r: r["s"] == "GAME" and not r["fav"])):
    calib(nm, f)
print("\n== Simple fade rules (both sides tested) H-6h ==")
for nm, f in (("buy NO on SPREAD yes-mid 0.05-0.25", lambda r, s: r["s"] == "SPREAD" and s == "no" and .05 <= r["mid"] < .25),
              ("buy YES on SPREAD yes-mid 0.05-0.25", lambda r, s: r["s"] == "SPREAD" and s == "yes" and .05 <= r["mid"] < .25),
              ("buy NO SPREAD longshot yes-mid 0.01-0.10", lambda r, s: r["s"] == "SPREAD" and s == "no" and r["mid"] < .10),
              ("buy NO TOTAL longshot yes-mid 0.01-0.10", lambda r, s: r["s"] == "TOTAL" and s == "no" and r["mid"] < .10),
              ("buy NO GAME+SPREAD+TOTAL yes-mid<0.10", lambda r, s: s == "no" and r["mid"] < .10),
              ("GAME gap>0 any H (dedup H=6)", lambda r, s: r["s"] == "GAME" and ev(r, s) > 0),
              ("buy NO on TOTAL yes-mid 0.05-0.25", lambda r, s: r["s"] == "TOTAL" and s == "no" and .05 <= r["mid"] < .25),
              ("buy YES GAME dog mid 0.25-0.45", lambda r, s: r["s"] == "GAME" and s == "yes" and .25 <= r["mid"] < .45),
              ("buy YES GAME fav mid 0.55-0.75", lambda r, s: r["s"] == "GAME" and s == "yes" and .55 <= r["mid"] < .75),
              ("buy NO SPREAD fav-side near line", lambda r, s: r["s"] == "SPREAD" and s == "no" and r["fav"] and abs(r["strike"] - r["line"]) <= 1.5),
              ("buy YES SPREAD dog-side near line", lambda r, s: r["s"] == "SPREAD" and s == "yes" and not r["fav"] and abs(r["strike"] + 0 - r["line"]) <= 1.5),
              ("buy UNDER (NO) TOTAL strike=line+-1", lambda r, s: r["s"] == "TOTAL" and s == "no" and abs(r["strike"] - r["total"]) <= 1)):
    split(nm, lambda r, s, f=f: r["H"] == 6 and f(r, s))
