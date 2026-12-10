"""Kil Capital pods: a multi-pod paper fund marked to real prices.

PAPER ONLY. Nothing here connects to a brokerage, holds a key or sends an order anywhere. Prices come from a
read-only public source (Yahoo by default); fills are modelled from the last price plus a spread and impact cost.
Every order passes `check` on the server, so a limit cannot be skipped from the page.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .strategies import BY_ID, GATE, STRATEGIES, simulate

START = 10_000_000.0
FIRM_GROSS_X = 4.0
SOFT, HARD = -0.05, -0.10          # pod drawdown from high-water mark: halve limits / lock
BORROW, FINANCE = 0.005, 0.05      # assumed yearly cost of borrowing shorts / financing longs above pod capital
STALE_S = 20 * 60                  # no SPY bar for this long during the session means the market is shut (holiday)
NY = ZoneInfo("America/New_York")

# symbol: (yahoo ticker, name, class, sector, factor loadings).  Loadings are hand-set estimates used for the
# factor and stress views only; value at risk uses real return history.
U = {
    "AAPL": ("AAPL", "Apple", "EQ", "Technology", {"mkt": 1.1, "mom": .2, "val": -.2, "size": -.3}),
    "MSFT": ("MSFT", "Microsoft", "EQ", "Technology", {"mkt": 1.0, "mom": .3, "val": -.2, "size": -.3}),
    "NVDA": ("NVDA", "Nvidia", "EQ", "Technology", {"mkt": 1.7, "mom": .9, "val": -.5, "size": -.2}),
    "AMD": ("AMD", "AMD", "EQ", "Technology", {"mkt": 1.6, "mom": .3, "val": -.4}),
    "CRM": ("CRM", "Salesforce", "EQ", "Technology", {"mkt": 1.2, "mom": .2, "val": -.3}),
    "GOOGL": ("GOOGL", "Alphabet", "EQ", "Communication", {"mkt": 1.1, "mom": .2, "size": -.3}),
    "META": ("META", "Meta", "EQ", "Communication", {"mkt": 1.3, "mom": .6, "val": -.2, "size": -.2}),
    "NFLX": ("NFLX", "Netflix", "EQ", "Communication", {"mkt": 1.2, "mom": .5, "val": -.4}),
    "AMZN": ("AMZN", "Amazon", "EQ", "Discretionary", {"mkt": 1.2, "mom": .3, "val": -.3, "size": -.3}),
    "TSLA": ("TSLA", "Tesla", "EQ", "Discretionary", {"mkt": 1.9, "mom": .5, "val": -.7}),
    "HD": ("HD", "Home Depot", "EQ", "Discretionary", {"mkt": 1.0, "val": .1, "rates": .3}),
    "NKE": ("NKE", "Nike", "EQ", "Discretionary", {"mkt": 1.0, "mom": -.4, "val": .2}),
    "JPM": ("JPM", "JPMorgan", "EQ", "Financials", {"mkt": 1.1, "val": .5, "rates": -.4}),
    "GS": ("GS", "Goldman Sachs", "EQ", "Financials", {"mkt": 1.3, "val": .4, "rates": -.3}),
    "BAC": ("BAC", "Bank of America", "EQ", "Financials", {"mkt": 1.2, "val": .6, "rates": -.5}),
    "XOM": ("XOM", "Exxon Mobil", "EQ", "Energy", {"mkt": .8, "val": .5, "oil": .35}),
    "CVX": ("CVX", "Chevron", "EQ", "Energy", {"mkt": .8, "val": .5, "oil": .35}),
    "OXY": ("OXY", "Occidental", "EQ", "Energy", {"mkt": 1.0, "val": .6, "oil": .55, "size": .3}),
    "UNH": ("UNH", "UnitedHealth", "EQ", "Health care", {"mkt": .6, "val": .1}),
    "LLY": ("LLY", "Eli Lilly", "EQ", "Health care", {"mkt": .6, "mom": .7, "val": -.4}),
    "PFE": ("PFE", "Pfizer", "EQ", "Health care", {"mkt": .6, "mom": -.4, "val": .6}),
    "CAT": ("CAT", "Caterpillar", "EQ", "Industrials", {"mkt": 1.1, "val": .3, "oil": .1}),
    "BA": ("BA", "Boeing", "EQ", "Industrials", {"mkt": 1.4, "mom": -.3}),
    "GE": ("GE", "GE Aerospace", "EQ", "Industrials", {"mkt": 1.2, "mom": .5}),
    "WMT": ("WMT", "Walmart", "EQ", "Staples", {"mkt": .5, "mom": .3}),
    "COST": ("COST", "Costco", "EQ", "Staples", {"mkt": .8, "mom": .4, "val": -.3}),
    "KO": ("KO", "Coca-Cola", "EQ", "Staples", {"mkt": .5, "val": .2, "rates": .2}),
    "SPY": ("SPY", "S&P 500 ETF", "ETF", "Index", {"mkt": 1.0}),
    "QQQ": ("QQQ", "Nasdaq 100 ETF", "ETF", "Index", {"mkt": 1.2, "mom": .3, "val": -.3}),
    "IWM": ("IWM", "Russell 2000 ETF", "ETF", "Index", {"mkt": 1.2, "size": 1.0}),
    "XLE": ("XLE", "Energy sector ETF", "ETF", "Energy", {"mkt": .9, "val": .5, "oil": .4}),
    "XLF": ("XLF", "Financials sector ETF", "ETF", "Financials", {"mkt": 1.1, "val": .5, "rates": -.4}),
    "TLT": ("TLT", "20+ yr Treasury ETF", "ETF", "Rates", {"rates": 1.6}),
    "HYG": ("HYG", "High yield bond ETF", "ETF", "Credit", {"mkt": .35, "rates": .3}),
    "GLD": ("GLD", "Gold ETF", "ETF", "Commodities", {"usd": -1.2, "rates": .3}),
    "USO": ("USO", "Oil ETF", "ETF", "Commodities", {"oil": 1.0, "mkt": .2}),
    "UUP": ("UUP", "US dollar ETF", "ETF", "FX", {"usd": 1.0}),
    "VIXY": ("VIXY", "VIX futures ETF", "VOL", "Volatility", {"mkt": -4.5}),
    "BTC": ("BTC-USD", "Bitcoin", "CRYPTO", "Crypto", {"crypto": 1.0, "mkt": .6}),
    "ETH": ("ETH-USD", "Ether", "CRYPTO", "Crypto", {"crypto": 1.2, "mkt": .7}),
}
SYMS = list(U)
FNAME = {"mkt": "Market beta", "mom": "Momentum", "val": "Value", "size": "Size", "rates": "Rates (bond px)",
         "oil": "Oil", "usd": "Dollar", "crypto": "Crypto"}
SPREAD_BPS = {"EQ": 2, "ETF": 1, "CRYPTO": 5, "VOL": 5}

PODS = [
    dict(id="axe", name="Principal book", pm="Carson (CIO)", cap=2.0e6, grossX=2.0, netMax=1.0, nameMax=.35, varMax=.045,
         style="Concentrated, high-conviction positions the principal owns personally"),
    dict(id="lse", name="Fundamental long/short", pm="Open seat", cap=2.0e6, grossX=3.0, netMax=.30, nameMax=.20, varMax=.030,
         style="Sector-specialist stock picking, low net, earns the spread between longs and shorts"),
    dict(id="event", name="Event & special situations", pm="Open seat", cap=1.2e6, grossX=2.5, netMax=.60, nameMax=.25, varMax=.035,
         style="Mergers, spin-offs, restructurings and other dated catalysts"),
    dict(id="macro", name="Global macro", pm="Open seat", cap=1.5e6, grossX=3.0, netMax=1.0, nameMax=.40, varMax=.035,
         style="Rates, dollar, commodities and index views expressed through liquid ETFs"),
    dict(id="quant", name="Quant & stat arb", pm="Open seat", cap=1.5e6, grossX=4.0, netMax=.10, nameMax=.15, varMax=.020,
         style="Market-neutral pairs and baskets, many small bets, rules written before trading"),
    dict(id="vol", name="Volatility", pm="Open seat", cap=0.6e6, grossX=2.0, netMax=1.0, nameMax=.50, varMax=.060,
         style="Long or short volatility against index exposure; tail hedge for the firm"),
]
POD = {p["id"]: p for p in PODS}
SCEN = [
    dict(n="Equity crash", d="Market −20%, momentum unwinds, crypto −30%, flight to bonds",
         f={"mkt": -.20, "mom": -.05, "rates": .05, "crypto": -.30, "oil": -.15, "usd": .03}),
    dict(n="Momentum crash", d="Crowded winners −15% relative, market −7%", f={"mom": -.15, "mkt": -.07, "val": .05}),
    dict(n="Rates spike", d="Long bonds −10%, equities −6%, dollar up", f={"rates": -.10, "mkt": -.06, "val": .03, "usd": .03}),
    dict(n="Oil shock", d="Oil +30%, market −4%", f={"oil": .30, "mkt": -.04}),
    dict(n="Crypto winter", d="Crypto −50%, market −3%", f={"crypto": -.50, "mkt": -.03}),
    dict(n="Melt-up", d="Market +10%, momentum +5%, crypto +20%", f={"mkt": .10, "mom": .05, "crypto": .20}),
]


def _sd(x):
    """Signed dollars: +$1,200 / −$1,200."""
    return f"{'+' if x >= 0 else '−'}${abs(x):,.0f}"


def _seal(prev_hash, r):
    """Hash of one finished day, chained to the day before it."""
    return hashlib.sha256(f"{prev_hash}|{r['d']}|{r['nav']:.2f}|{r['pnl']:.2f}".encode()).hexdigest()


def _backtests():
    try:
        return json.loads((Path(__file__).resolve().parent / "backtest_results.json").read_text())
    except (OSError, ValueError):
        return {}


class OrderError(ValueError):
    pass


class YahooSource:
    """Read-only public prices.  One batch call for a year of daily bars, one for the latest 5-minute bars."""
    name = "Yahoo Finance (may be delayed)"

    def fetch(self, syms):
        import yfinance as yf
        tick = {U[s][0]: s for s in syms}
        if not getattr(self, "_daily", None) or time.time() - self._daily[0] > 1800:      # a year of bars changes slowly; spare Yahoo
            self._daily = (time.time(), yf.download(list(tick), period="1y", interval="1d", auto_adjust=True, progress=False, threads=True))
        d = self._daily[1]
        close, vol = d["Close"].rename(columns=tick), d["Volume"].rename(columns=tick)
        days = close["SPY"].dropna().index                      # business days; crypto trades weekends too
        close, vol = close.ffill().reindex(days), vol.reindex(days)
        m = yf.download(list(tick), period="5d", interval="5m", progress=False, threads=True)["Close"].rename(columns=tick).ffill()
        out = {"dates": [x.strftime("%Y-%m-%d") for x in days], "close": {}, "adv": {}, "last": {}}
        for s in syms:
            c = [float(x) for x in close[s].dropna()]
            if len(c) < 30:
                continue
            out["close"][s] = c
            dv = (close[s] * vol[s]).dropna().tail(20)
            out["adv"][s] = float(dv.mean()) if len(dv) and dv.mean() > 0 else 0.0
            last = m[s].dropna() if s in m else []
            out["last"][s] = float(last.iloc[-1]) if len(last) else c[-1]
        spy = m["SPY"].dropna() if "SPY" in m else []
        out["spy_ts"] = spy.index[-1].timestamp() if len(spy) else 0.0
        return out


class PodFund:
    def __init__(self, path, source=None, linked=None, refresh_s=60, clock=time.time, backtests=None):
        self.path, self.source, self.linked = Path(path), source or YahooSource(), linked
        self.bt = _backtests() if backtests is None else backtests
        self.refresh_s, self.clock = refresh_s, clock
        self._lock = threading.RLock()
        self.px, self.hist, self.adv, self.dates = {}, {}, {}, []
        self.last_ok, self.error, self._rets, self._beta, self.spy_ts = 0.0, None, {}, {}, 0.0
        self.S = self._load()

    # ---- state ------------------------------------------------------------------------------
    def _blank(self):
        return {"v": 1, "pos": {p["id"]: {} for p in PODS},
                "st": {p["id"]: {"cap": p["cap"], "real": 0.0, "fees": 0.0, "peak": p["cap"], "last": "ok"} for p in PODS},
                "orders": [], "fills": [], "clear": [], "recs": [], "ideas": [], "restricted": [], "mnpi": [], "log": [], "oid": 1, "auto": {}}

    def _load(self):
        try:
            s = json.loads(self.path.read_text())
            if s.get("v") == 1:
                b = self._blank()
                for k, v in b.items():
                    s.setdefault(k, v)
                for p in PODS:
                    s["pos"].setdefault(p["id"], {})
                    s["st"].setdefault(p["id"], b["st"][p["id"]])
                return s
        except (OSError, ValueError):
            pass
        return self._blank()

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.S))
        tmp.replace(self.path)

    def reset(self):
        with self._lock:
            self.S = self._blank()
            self._roll()
            self._save()

    # ---- prices -----------------------------------------------------------------------------
    def refresh(self, force=False):
        with self._lock:
            if not force and self.px and self.clock() - self.last_ok < self.refresh_s:
                return
            try:
                d = self.source.fetch(SYMS)
                if "SPY" not in d["close"]:
                    raise RuntimeError("price source returned no SPY history")
                self.dates, self.hist, self.adv, self.px = d["dates"], d["close"], d["adv"], d["last"]
                self._rets, self._beta, self.last_ok, self.error = {}, {}, self.clock(), None
                self.spy_ts = float(d.get("spy_ts") or 0.0)
            except Exception as e:  # keep the last good prices and say so
                self.error = f"{type(e).__name__}: {e}"[:300]
                if not self.px:
                    return
            self._roll()
            self._autopilot()
            self._save()

    def _today(self):
        d = datetime.fromtimestamp(self.clock(), NY)
        while d.weekday() >= 5:                                   # weekend crypto moves land on Friday's record
            d -= timedelta(days=1)
        return d.strftime("%Y-%m-%d")

    def _stamp(self):
        return datetime.fromtimestamp(self.clock(), NY).strftime("%Y-%m-%d %H:%M")

    def market_open(self):
        """US stock session: weekday 9:30-16:00 New York, and SPY actually printing (so holidays read as shut)."""
        d = datetime.fromtimestamp(self.clock(), NY)
        mins = d.hour * 60 + d.minute
        return d.weekday() < 5 and 570 <= mins < 960 and self.clock() - self.spy_ts <= STALE_S

    def can_fill(self, sym):
        return U[sym][2] == "CRYPTO" or self.market_open()

    def _slip(self, o):
        px = self.px[o["sym"]]
        bps = SPREAD_BPS.get(U[o["sym"]][2], 2) + 10 * math.sqrt(o["qty"] * px / max(self.adv.get(o["sym"], 0.0), 1.0))
        return px * (1 + (1 if o["side"] == "Buy" else -1) * bps / 1e4)

    def _prev_close(self, s):
        h = self.hist[s]
        return h[-2] if self.dates and self.dates[-1] >= self._today() and len(h) > 1 else h[-1]

    def _roll(self):
        """Mark the book: fill crossed limit orders, update today's record, high-water marks and stops."""
        S = self.S
        for o in S["orders"]:
            if o["status"] == "Working" and o["sym"] in self.px and self.can_fill(o["sym"]):
                p = self.px[o["sym"]]
                if o.get("queued") or (p <= o["limit"] if o["side"] == "Buy" else p >= o["limit"]):
                    if self.check(o)["ok"]:
                        self._fill(o, self._slip(o) if o.get("queued") else o["limit"])
                    else:
                        o["status"] = "Rejected"
                        S["log"].insert(0, {"t": self._stamp(), "x": f"Working order {o['side']} {o['sym']} rejected at fill: limits changed"})
        S["orders"] = [o for o in S["orders"] if o["status"] == "Working"][:100]
        nv, today, spy = self.nav(), self._today(), self.px.get("SPY", 0.0)
        pods = {p["id"]: self.pod_pnl(p["id"]) for p in PODS}
        if not S["recs"]:
            S["recs"].append({"d": today, "nav": START, "pnl": 0.0, "beta": 0.0, "pods": {}, "beta0": 0.0, "spy0": spy})
        if S["recs"][-1]["d"] != today:
            for p in PODS:                                        # one day of borrow and financing, charged at the day roll
                st, m = S["st"][p["id"]], self.pos_map(p["id"])
                cost = (sum(-n for n in m.values() if n < 0) * BORROW + max(0.0, sum(n for n in m.values() if n > 0) - st["cap"]) * FINANCE) / 252
                st["fees"] += cost
                st["carry"] = st.get("carry", 0.0) + cost
            nv, pods = self.nav(), {p["id"]: self.pod_pnl(p["id"]) for p in PODS}
            S["recs"].append({"d": today, "nav": nv, "pnl": 0.0, "beta": 0.0, "pods": pods,
                              "beta0": self.expo()["beta"], "spy0": self._prev_close("SPY") if "SPY" in self.hist else spy})
        r = S["recs"][-1]
        if len(S["recs"]) > 1:
            r["nav"], r["pnl"], r["pods"] = nv, nv - S["recs"][-2]["nav"], pods
            r["beta"] = r["beta0"] * (spy / r["spy0"] - 1) if r.get("spy0") else 0.0
        h = ""
        for x in S["recs"][:-1]:                                  # every finished day is sealed once and never rewritten
            if "h" not in x:
                x["h"] = _seal(h, x)
            h = x["h"]
        for p in PODS:
            st = S["st"][p["id"]]
            st["peak"] = max(st["peak"], self.pod_eq(p["id"]))
            now = self.status(p["id"])
            if now != "ok" and st.get("last") != now:
                S["log"].insert(0, {"t": self._stamp(), "x": p["name"] + (" hit the −10% stop: locked to risk-reducing orders"
                                                                          if now == "locked" else " hit the −5% stop: limits halved")})
            st["last"] = now
        del S["log"][200:]
        d = datetime.fromtimestamp(self.clock(), NY)
        if d.weekday() < 5 and d.hour * 60 + d.minute >= 970 and S.get("last_report") != today:   # 16:10 New York
            try:
                out = self.path.parent / "pod_reports"
                out.mkdir(parents=True, exist_ok=True)
                S["last_report"] = today
                (out / f"{today}.md").write_text(self.report(fresh=False))
            except OSError:
                pass

    # ---- book maths -------------------------------------------------------------------------
    def pod_pnl(self, p):
        st = self.S["st"][p]
        return st["real"] - st["fees"] + sum(x["q"] * (self.px.get(s, x["avg"]) - x["avg"]) for s, x in self.S["pos"][p].items())

    def _linked(self):
        try:
            d = self.linked() if self.linked else None
            return None if not d else {"cap": float(d["start_cash"]), "pnl": float(d["total_pnl"])}
        except Exception:
            return None

    def nav(self):
        k = self._linked()
        return START + sum(self.pod_pnl(p["id"]) for p in PODS) + (k["pnl"] if k else 0.0)

    def pod_eq(self, p):
        return self.S["st"][p]["cap"] + self.pod_pnl(p)

    def pod_dd(self, p):
        return self.pod_eq(p) / self.S["st"][p]["peak"] - 1

    def status(self, p):
        d = self.pod_dd(p)
        return "locked" if d <= HARD else "reduced" if d <= SOFT else "ok"

    def pos_map(self, pod=None, extra=None):
        m = {}
        for p in PODS:
            if pod and p["id"] != pod:
                continue
            for s, x in self.S["pos"][p["id"]].items():
                m[s] = m.get(s, 0.0) + x["q"] * self.px.get(s, x["avg"])
        for s, n in (extra or {}).items():
            m[s] = m.get(s, 0.0) + n
        return m

    def expo(self, pod=None, extra=None):
        long = short = beta = 0.0
        sec, fac = {}, {}
        for s, n in self.pos_map(pod, extra).items():
            if not n:
                continue
            long, short = long + max(n, 0), short + max(-n, 0)
            sec[U[s][3]] = sec.get(U[s][3], 0.0) + n
            for k, v in U[s][4].items():
                fac[k] = fac.get(k, 0.0) + n * (self.beta(s) if k == "mkt" else v)
            beta += n * self.beta(s)
        return {"long": long, "short": short, "gross": long + short, "net": long - short, "beta": beta, "sec": sec, "fac": fac}

    def rets(self, s):
        if s not in self._rets:
            h = self.hist.get(s, [])[-251:]
            self._rets[s] = [h[i] / h[i - 1] - 1 for i in range(1, len(h))]
        return self._rets[s]

    def beta(self, s):
        """Market beta fitted on real history: slope of the symbol's daily returns on SPY's.  Falls back to the hand-set value."""
        if s not in self._beta:
            a, b = self.rets(s), self.rets("SPY")
            T = min(len(a), len(b))
            fit = None
            if T >= 40:
                a, b = a[-T:], b[-T:]
                ma, mb = sum(a) / T, sum(b) / T
                var = sum((x - mb) ** 2 for x in b)
                fit = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / var if var > 0 else None
            self._beta[s] = fit if fit is not None else U[s][4].get("mkt", 0.0)
        return self._beta[s]

    def hvar(self, m):
        """Historical value at risk: replay the last ~250 real daily returns against these dollar positions."""
        syms = [s for s, n in m.items() if n and self.rets(s)]
        if not syms:
            return {"v95": 0.0, "v99": 0.0, "es": 0.0}
        T = min(len(self.rets(s)) for s in syms)
        pl = sorted(sum(m[s] * self.rets(s)[-T + t] for s in syms) for t in range(T))
        i95, i99 = int(T * .05), max(0, int(T * .01))
        return {"v95": -pl[i95], "v99": -pl[i99], "es": -sum(pl[:i99 + 1]) / (i99 + 1)}

    def scen_pnl(self, sc, m):
        load = lambda s, k: self.beta(s) if k == "mkt" else U[s][4].get(k, 0.0)
        return sum(n * max(-.95, min(3.0, sum(load(s, k) * v for k, v in sc["f"].items()))) for s, n in m.items())

    def stats(self):
        R = self.S["recs"]
        r = [R[i]["pnl"] / R[i - 1]["nav"] for i in range(1, len(R))]
        n = len(r)
        out = {"n": n, "sharpe": 0.0, "sortino": 0.0, "mdd": 0.0, "hit": 0.0, "best": 0.0, "worst": 0.0, "vol": 0.0,
               "ret": self.nav() / START - 1}
        if n < 2:
            return out
        m = sum(r) / n
        sd = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))
        dsd = math.sqrt(sum(min(x, 0) ** 2 for x in r) / n)
        pk, mdd = -1e99, 0.0
        for x in R:
            pk = max(pk, x["nav"])
            mdd = min(mdd, x["nav"] / pk - 1)
        out.update(sharpe=m / sd * math.sqrt(252) if sd else 0.0, sortino=m / dsd * math.sqrt(252) if dsd else 0.0, mdd=mdd,
                   hit=sum(x > 0 for x in r) / n, best=max(r), worst=min(r), vol=sd * math.sqrt(252))
        return out

    def record_check(self):
        """Recompute the chain over finished days.  A changed NAV, P&L or date breaks every hash after it."""
        h, n = "", 0
        for x in self.S["recs"][:-1]:
            if x.get("h") != _seal(h, x):
                return {"ok": False, "sealed": n, "bad": x["d"], "head": h}
            h, n = x["h"], n + 1
        return {"ok": True, "sealed": n, "bad": None, "head": h}

    def correlations(self, top=8):
        """Pairwise correlation of the largest positions from real returns.  Two positions that move together in the
        direction held (correlation times the sign of both positions above 0.8) are one bet sized twice."""
        m = self.pos_map()
        syms = [s for s, n in sorted(m.items(), key=lambda x: -abs(x[1])) if n and len(self.rets(s)) >= 40][:top]
        T = min((len(self.rets(s)) for s in syms), default=0)

        def corr(a, b):
            x, y = self.rets(a)[-T:], self.rets(b)[-T:]
            mx, my = sum(x) / T, sum(y) / T
            sx, sy = math.sqrt(sum((v - mx) ** 2 for v in x)), math.sqrt(sum((v - my) ** 2 for v in y))
            return sum((u - mx) * (v - my) for u, v in zip(x, y)) / (sx * sy) if sx and sy else 0.0
        mat = [[1.0 if a == b else corr(a, b) for b in syms] for a in syms]
        flags = [[syms[i], syms[j], mat[i][j]] for i in range(len(syms)) for j in range(i + 1, len(syms))
                 if mat[i][j] * (1 if m[syms[i]] * m[syms[j]] > 0 else -1) > .8]
        return {"syms": syms, "m": mat, "flags": flags, "dir": {s: "long" if m[s] > 0 else "short" for s in syms}}

    def pod_sharpe(self, p):
        R = self.S["recs"]
        r = [(R[i].get("pods") or {}).get(p, 0.0) - (R[i - 1].get("pods") or {}).get(p, 0.0) for i in range(1, len(R))]
        if len(r) < 2:
            return 0.0
        m = sum(r) / len(r)
        sd = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1))
        return m / sd * math.sqrt(252) if sd else 0.0

    # ---- orders -----------------------------------------------------------------------------
    def _clean(self, o):
        """Validate an order from the page.  Raises OrderError with a message a person can act on."""
        pod, sym = str(o.get("pod", "")), str(o.get("sym", "")).upper().strip()
        if pod not in POD:
            raise OrderError("Pick a pod.")
        if sym not in U:
            raise OrderError("Pick a symbol from the list.")
        if sym not in self.px:
            raise OrderError(f"No price for {sym} right now.")
        side, typ = o.get("side"), o.get("type", "Market")
        if side not in ("Buy", "Sell") or typ not in ("Market", "Limit"):
            raise OrderError("Side must be Buy or Sell and type Market or Limit.")
        try:
            qty = float(o.get("qty") or 0)
            limit = float(o.get("limit") or 0)
        except (TypeError, ValueError):
            raise OrderError("Quantity and limit must be numbers.")
        qty = round(qty, 4) if U[sym][2] == "CRYPTO" else float(int(qty))
        if not (0 < qty <= 1e8) or not math.isfinite(qty):
            raise OrderError("Quantity must be above zero.")
        if typ == "Limit" and not (limit > 0 and math.isfinite(limit)):
            raise OrderError("A limit order needs a limit price.")
        idea = next((i["id"] for i in self.S["ideas"] if i["id"] == o.get("idea") and i["pod"] == pod and i["sym"] == sym), None)
        return {"pod": pod, "sym": sym, "side": side, "qty": qty, "type": typ, "limit": limit, "note": str(o.get("note") or "")[:200], "idea": idea}

    def check(self, o):
        """Every pre-trade check, in order.  `ok` is False if any fails; the order is then blocked."""
        pod, st, sym = POD[o["pod"]], self.S["st"][o["pod"]], o["sym"]
        px, sgn = self.px[sym], 1 if o["side"] == "Buy" else -1
        cur = self.S["pos"][o["pod"]].get(sym, {"q": 0})["q"]
        post = cur + sgn * o["qty"]
        reducing = abs(post) < abs(cur) and (post == 0 or (post > 0) == (cur > 0))
        status = self.status(o["pod"])
        hc = .5 if status == "reduced" else 1.0
        ordn = sgn * o["qty"] * px
        c = []

        def add(n, ok, d):
            c.append({"n": n, "ok": bool(ok), "d": d})
        R = next((r for r in self.S["restricted"] if r["sym"] == sym), None)
        add("Restricted list", not R, f"{sym} is restricted: {R['reason']}" if R else "Not restricted")
        add("Pod status", status != "locked" or reducing,
            ("Pod is locked; risk-reducing order allowed" if reducing else "Pod is locked at the −10% stop. Only orders that reduce a position are allowed.")
            if status == "locked" else "Pod is past the −5% stop: limits are halved" if status == "reduced" else "Trading normally")
        name, name_lim = abs(post * px), pod["nameMax"] * st["cap"] * hc
        add("Single-name limit", reducing or name <= name_lim, f"${name:,.0f} after the trade vs ${name_lim:,.0f} limit")
        e, gl, nl = self.expo(o["pod"], {sym: ordn}), pod["grossX"] * st["cap"] * hc, pod["netMax"] * st["cap"]
        add("Pod gross", reducing or e["gross"] <= gl, f"${e['gross']:,.0f} vs ${gl:,.0f} limit ({pod['grossX'] * hc:g}× capital)")
        add("Pod net", reducing or abs(e["net"]) <= nl, f"{_sd(e['net'])} vs ±${nl:,.0f} limit")
        v, vl = self.hvar(self.pos_map(o["pod"], {sym: ordn}))["v99"], pod["varMax"] * st["cap"] * hc
        add("Pod VaR (1 day, 99%)", reducing or v <= vl, f"${v:,.0f} vs ${vl:,.0f} limit")
        fg, fl = self.expo(None, {sym: ordn})["gross"], FIRM_GROSS_X * self.nav()
        add("Firm gross", reducing or fg <= fl, f"${fg:,.0f} vs ${fl:,.0f} limit ({FIRM_GROSS_X:g}× NAV)")
        adv = self.adv.get(sym, 0.0)
        add("Liquidity", adv > 0 and abs(ordn) <= .1 * adv,
            f"{abs(ordn) / adv:.2%} of 20-day average dollar volume (limit 10%)" if adv > 0 else "No volume data for this symbol")
        if o["type"] == "Limit":
            add("Limit price", abs(o["limit"] / px - 1) <= .05, f"Limit {o['limit']:,.2f} vs last {px:,.2f} (must be within 5%)")
        return {"ok": all(x["ok"] for x in c), "c": c, "notional": abs(ordn)}

    def preview(self, raw):
        with self._lock:
            self.refresh()
            try:
                return self.check(self._clean(raw))
            except OrderError as e:
                return {"ok": False, "c": [{"n": "Order", "ok": False, "d": str(e)}], "notional": 0}

    def submit(self, raw):
        with self._lock:
            self.refresh()
            return self._submit(raw)

    def _submit(self, raw):
        o = self._clean(raw)
        r = self.check(o)
        S = self.S
        o["id"], o["t"] = S["oid"], self._stamp()
        S["oid"] += 1
        fails = [x["n"] for x in r["c"] if not x["ok"]]
        S["clear"].insert(0, {k: o[k] for k in ("id", "t", "pod", "sym", "side", "qty", "type")} | {"ok": r["ok"], "fails": fails})
        del S["clear"][300:]
        if not r["ok"]:
            self._save()
            return {"ok": False, "message": "Order blocked: " + ", ".join(fails), "checks": r["c"]}
        if o["type"] == "Market" and self.can_fill(o["sym"]):
            self._fill(o, self._slip(o))
            msg = f"Filled: {o['side']} {o['qty']:g} {o['sym']} at {S['fills'][0]['px']:,.2f}"
        elif o["type"] == "Market":
            o["status"], o["queued"] = "Working", True
            S["orders"].insert(0, o)
            msg = f"The stock market is closed. {o['side']} {o['qty']:g} {o['sym']} is queued and fills at the next open."
        else:
            o["status"] = "Working"
            S["orders"].insert(0, o)
            msg = f"Limit order working: {o['side']} {o['qty']:g} {o['sym']} at {o['limit']:,.2f}"
        self._roll()
        self._save()
        return {"ok": True, "message": msg, "checks": r["c"]}

    def _fill(self, o, px):
        sgn, ps, st = (1 if o["side"] == "Buy" else -1), self.S["pos"][o["pod"]], self.S["st"][o["pod"]]
        cur = ps.get(o["sym"], {"q": 0.0, "avg": 0.0})
        if cur["q"] == 0 or (cur["q"] > 0) == (sgn > 0):
            cur["avg"] = (cur["avg"] * abs(cur["q"]) + px * o["qty"]) / (abs(cur["q"]) + o["qty"])
            cur["q"] += sgn * o["qty"]
        else:
            closed = min(o["qty"], abs(cur["q"]))
            st["real"] += closed * (px - cur["avg"]) * (1 if cur["q"] > 0 else -1)
            cur["q"] = round(cur["q"] + sgn * o["qty"], 4)
            if cur["q"] and (cur["q"] > 0) == (sgn > 0):
                cur["avg"] = px
        if cur["q"]:
            ps[o["sym"]] = cur
        else:
            ps.pop(o["sym"], None)
        fee = o["qty"] * px * .00005
        st["fees"] += fee
        idea = next((i for i in self.S["ideas"] if i["id"] == o.get("idea")), None)
        if idea:                                                  # keep each pitch's own result, so it can be judged later
            q, avg = idea.get("q", 0.0), idea.get("avg", 0.0)
            if q == 0 or (q > 0) == (sgn > 0):
                idea["avg"], idea["q"] = (avg * abs(q) + px * o["qty"]) / (abs(q) + o["qty"]), q + sgn * o["qty"]
            else:
                closed = min(o["qty"], abs(q))
                idea["real"] = idea.get("real", 0.0) + closed * (px - avg) * (1 if q > 0 else -1)
                idea["q"] = round(q + sgn * o["qty"], 4)
                if idea["q"] and (idea["q"] > 0) == (sgn > 0):
                    idea["avg"] = px
            idea["cost"] = idea.get("cost", 0.0) + fee
        self.S["fills"].insert(0, {"id": o["id"], "t": self._stamp(), "pod": o["pod"], "sym": o["sym"], "side": o["side"],
                                   "qty": o["qty"], "px": px, "fee": fee, "note": o.get("note", "")})
        del self.S["fills"][300:]
        o["status"] = "Filled"

    # ---- strategies: rules that run a pod on their own, through the same checks as a person ----
    def _passed(self, sid):
        return bool(self.bt.get("strategies", {}).get(sid, {}).get("passed"))

    def set_strategy(self, sid, on):
        with self._lock:
            st = BY_ID.get(sid)
            if not st:
                raise OrderError("Unknown strategy.")
            if on and not self._passed(sid):
                raise OrderError(f"{st['name']} did not pass its backtest, so it cannot be switched on.")
            self.S["auto"][sid] = {"on": bool(on), "last": self.S["auto"].get(sid, {}).get("last"), "since": self._today() if on else None}
            self.S["log"].insert(0, {"t": self._stamp(), "x": f"Strategy {st['name']} switched {'on' if on else 'off'} for {POD[st['pod']]['name']}"})
            self.refresh(force=True)
            self._save()

    def _targets(self, st):
        """Dollar target per symbol for a strategy, from the same function the backtest ran."""
        eq = self.pod_eq(st["pod"])
        cut = -1 if self.dates and self.dates[-1] >= self._today() else None      # today's bar is replaced by the live price
        hist = {s: self.hist[s][:cut] + [self.px[s]] for s in st["universe"] if s in self.hist and s in self.px}
        return {s: w * eq for s, w in st["fn"](hist).items() if s in hist}

    def _autopilot(self):
        """Once a week or month, while the stock market is open, trade each switched-on strategy to its targets.
        Every order goes through check() like a person's order; a blocked order stays blocked."""
        if not self.market_open():
            return
        d = datetime.fromtimestamp(self.clock(), NY)
        for st in STRATEGIES:
            a = self.S["auto"].get(st["id"])
            key = "%d-W%02d" % d.isocalendar()[:2] if st["period"] == "weekly" else d.strftime("%Y-%m")
            if not a or not a.get("on") or a.get("last") == key or not self._passed(st["id"]):
                continue
            a["last"] = key
            eq, pos, orders = self.pod_eq(st["pod"]), self.S["pos"][st["pod"]], []
            for s, tgt in self._targets(st).items():
                cur = pos.get(s, {"q": 0.0})["q"]
                dq = tgt / self.px[s] - cur
                dq = round(dq, 4) if U[s][2] == "CRYPTO" else float(int(dq))
                if dq and (tgt == 0 or abs(dq * self.px[s]) >= .005 * eq):     # skip trades too small to matter
                    orders.append((dq * self.px[s], s, dq))
            done = blocked = 0
            for _, s, dq in sorted(orders):                        # sells first, so buys have room under the limits
                r = self._submit({"pod": st["pod"], "sym": s, "side": "Buy" if dq > 0 else "Sell", "qty": abs(dq),
                                  "type": "Market", "note": f"auto: {st['name']}"})
                done, blocked = done + r["ok"], blocked + (not r["ok"])
            self.S["log"].insert(0, {"t": self._stamp(), "x": f"{st['name']} rebalanced {POD[st['pod']]['name']}: {done} orders filled"
                                     + (f", {blocked} blocked by the checks" if blocked else "")})

    def _tracking(self, st, a):
        """Live result against what the tested rule says the same days should have returned (up to the last 30)."""
        if not a.get("on") or not a.get("since") or len(self.dates) < 40:
            return None
        start = max(a["since"], self.dates[-30])
        n = len(self.dates)
        close = {s: [None] * (n - len(self.hist[s])) + list(self.hist[s]) for s in st["universe"] if s in self.hist}
        if len(close) < len(st["universe"]):
            return None
        sim = simulate(st, self.dates, close, {s: U[s][2] for s in close}, start=start)
        R = [r for r in self.S["recs"] if r["d"] >= start and st["pod"] in (r.get("pods") or {})]
        if len(sim) < 6 or len(R) < 6:
            return {"days": min(len(sim), len(R)), "ready": False}
        cap = self.S["st"][st["pod"]]["cap"] or 1.0
        live, tested = (R[-1]["pods"][st["pod"]] - R[0]["pods"][st["pod"]]) / cap, sim[-1][1] / sim[0][1] - 1
        return {"days": len(R), "ready": True, "live": live, "tested": tested, "gap": live - tested}

    # ---- capital by rule ----------------------------------------------------------------------
    def allocation(self):
        """Suggested capital per pod: its starting capital, scaled up to 1.5x for a good record and down to 0.5x for
        a bad one (by Sharpe ratio), halved again if the pod is locked.  Needs 20 days of record before it moves anything."""
        n = len(self.S["recs"]) - 1
        rows, tot = [], 0.0
        for p in PODS:
            cur, sh, status = self.S["st"][p["id"]]["cap"], self.pod_sharpe(p["id"]), self.status(p["id"])
            traded = any((r.get("pods") or {}).get(p["id"]) for r in self.S["recs"])
            if n < 20 or not traded:
                tgt, why = cur, f"needs 20 days of record ({max(n, 0)} so far)" if n < 20 else "has not traded, so it keeps what it has"
            else:
                k = max(.5, min(1.5, 1 + .25 * sh)) * (.5 if status == "locked" else 1.0)
                tgt, why = p["cap"] * k, f"Sharpe {sh:.2f}" + (", locked at its stop" if status == "locked" else "")
            rows.append({"pod": p["id"], "name": p["name"], "cap": cur, "target": tgt, "why": why})
            tot += tgt
        for r in rows:
            r["target"] = round(r["target"] * min(1.0, START / tot) if tot else 0.0, -3)
        return {"ready": n >= 20, "rows": rows, "last": self.S.get("alloc_last")}

    def apply_allocation(self):
        with self._lock:
            a = self.allocation()
            if not a["ready"]:
                raise OrderError("Capital moves by rule only after 20 trading days of record.")
            for r in a["rows"]:
                st = self.S["st"][r["pod"]]
                if abs(r["target"] - st["cap"]) >= 1000:
                    self.S["log"].insert(0, {"t": self._stamp(), "x": f"Capital rule: {r['name']} from ${st['cap']:,.0f} to ${r['target']:,.0f} ({r['why']})"})
                    st["peak"] += r["target"] - st["cap"]
                    st["cap"] = r["target"]
            self.S["alloc_last"] = self._today()
            self._save()

    def _strategy_view(self):
        out = []
        for st in STRATEGIES:
            a, bt = self.S["auto"].get(st["id"], {}), self.bt.get("strategies", {}).get(st["id"])
            eq = self.pod_eq(st["pod"]) or 1.0
            out.append({"id": st["id"], "name": st["name"], "pod": st["pod"], "pod_name": POD[st["pod"]]["name"], "rule": st["rule"],
                        "period": st["period"], "on": bool(a.get("on")), "last": a.get("last"), "passed": self._passed(st["id"]), "bt": bt, "track": self._tracking(st, a),
                        "targets": sorted(((s, v / eq) for s, v in self._targets(st).items() if v), key=lambda x: -x[1])})
        return {"list": out, "gate": GATE, "from": self.bt.get("from"), "to": self.bt.get("to"), "spy": self.bt.get("spy")}

    def cancel(self, oid):
        with self._lock:
            for o in self.S["orders"]:
                if o["id"] == oid and o["status"] == "Working":
                    o["status"] = "Cancelled"
            self.S["orders"] = [o for o in self.S["orders"] if o["status"] == "Working"]
            self._save()

    # ---- principal's controls ---------------------------------------------------------------
    def set_capital(self, pod, amt):
        with self._lock:
            if pod not in POD or not (amt >= 0 and math.isfinite(amt)):
                raise OrderError("Enter a pod and a capital amount of zero or more.")
            others = sum(self.S["st"][p["id"]]["cap"] for p in PODS if p["id"] != pod)
            if others + amt > START:
                raise OrderError(f"That is more than the fund has. The most this pod can take is ${START - others:,.0f}.")
            st = self.S["st"][pod]
            self.S["log"].insert(0, {"t": self._stamp(), "x": f"Capital for {POD[pod]['name']} changed from ${st['cap']:,.0f} to ${amt:,.0f}"})
            st["peak"] += amt - st["cap"]
            st["cap"] = amt
            self._save()

    def reinstate(self, pod):
        with self._lock:
            if pod not in POD:
                raise OrderError("Unknown pod.")
            st = self.S["st"][pod]
            st["peak"], st["last"] = self.pod_eq(pod), "ok"
            self.S["log"].insert(0, {"t": self._stamp(), "x": f"Principal reinstated {POD[pod]['name']} and reset its high-water mark to ${st['peak']:,.0f}"})
            self._save()

    def add_idea(self, d):
        with self._lock:
            self.refresh()
            sym = str(d.get("sym", "")).upper().strip()
            if sym not in self.px or d.get("pod") not in POD or d.get("dir") not in ("Long", "Short"):
                raise OrderError("A pitch needs a symbol from the list, a pod and a direction.")
            try:
                target, stop, conv = float(d["target"]), float(d["stop"]), int(d.get("conv", 3))
            except (KeyError, TypeError, ValueError):
                raise OrderError("A pitch needs a target price and a stop price.")
            if not (target > 0 and stop > 0 and 1 <= conv <= 5):
                raise OrderError("Target and stop must be above zero and conviction 1 to 5.")
            t = lambda k, n=600: str(d.get(k) or "")[:n]
            self.S["ideas"].insert(0, {"id": int(self.clock() * 1000), "sym": sym, "dir": d["dir"], "pod": d["pod"], "title": t("title", 160),
                                       "thesis": t("thesis"), "variant": t("variant"), "catalyst": t("catalyst", 200), "cdate": t("cdate", 10),
                                       "entry": self.px[sym], "target": target, "stop": stop, "conv": conv, "status": "Pitched"})
            self._save()

    def idea_action(self, iid, action, lesson=""):
        with self._lock:
            new = {"approve": "Approved", "pass": "Passed", "close": "Closed", "live": "Live"}.get(action)
            if action == "close":
                i = next((x for x in self.S["ideas"] if x["id"] == iid), None)
                lesson = str(lesson or "").strip()[:300]
                if i and (i.get("real") or i.get("cost")) and not lesson:
                    raise OrderError("Write one line on what this trade taught you before closing the pitch.")
                if i and lesson:
                    i["lesson"] = lesson
            if action == "delete":
                self.S["ideas"] = [i for i in self.S["ideas"] if i["id"] != iid]
            elif new:
                for i in self.S["ideas"]:
                    if i["id"] == iid:
                        i["status"] = new
            else:
                raise OrderError("Unknown action.")
            self._save()

    def restrict(self, sym, reason):
        with self._lock:
            sym = str(sym).upper().strip()
            if sym not in U or not str(reason).strip():
                raise OrderError("Pick a symbol from the list and give a reason.")
            if not any(r["sym"] == sym for r in self.S["restricted"]):
                self.S["restricted"].insert(0, {"sym": sym, "reason": str(reason)[:200], "d": self._today()})
            self._save()

    def unrestrict(self, sym):
        with self._lock:
            self.S["restricted"] = [r for r in self.S["restricted"] if r["sym"] != sym]
            self.S["log"].insert(0, {"t": self._stamp(), "x": f"{sym} removed from the restricted list"})
            self._save()

    def log_mnpi(self, sym, src, what):
        with self._lock:
            sym = str(sym).upper().strip()
            if sym not in U or not str(src).strip() or not str(what).strip():
                raise OrderError("Pick a symbol and say who told you and what you learned.")
            self.S["mnpi"].insert(0, {"sym": sym, "src": str(src)[:120], "what": str(what)[:400], "d": self._today()})
            self.restrict(sym, "Inside information logged")

    # ---- everything the page shows -------------------------------------------------------------
    def _idea_view(self, i):
        px = self.px.get(i["sym"], i["entry"])
        sg = 1 if i["dir"] == "Long" else -1
        up, risk = (i["target"] / px - 1) * sg, (px / i["stop"] - 1) * sg
        d = abs(px - i["stop"])
        size = math.floor(self.S["st"][i["pod"]]["cap"] * .001 * i["conv"] / d) if d > 0 else 0
        pnl = i.get("real", 0.0) - i.get("cost", 0.0) + i.get("q", 0.0) * (px - i.get("avg", 0.0))
        return {**i, "last": px, "up": up, "risk": risk, "rr": up / risk if risk > 0 else 0.0, "size": size, "pnl": pnl, "held": i.get("q", 0.0)}

    def scorecard(self):
        """How closed pitches actually did, overall and by conviction.  Only pitches that were traded count."""
        done = [self._idea_view(i) for i in self.S["ideas"] if i["status"] == "Closed" and (i.get("real") or i.get("cost"))]
        def row(xs):
            n = len(xs)
            return {"n": n, "wins": sum(x["pnl"] > 0 for x in xs), "pnl": sum(x["pnl"] for x in xs),
                    "avg": sum(x["pnl"] for x in xs) / n if n else 0.0}
        return {"all": row(done), "by_conv": {c: row([x for x in done if x["conv"] == c]) for c in range(1, 6)}}

    def months(self):
        """Compounded return per calendar month, the table an investor asks for first."""
        out, R = {}, self.S["recs"]
        for i in range(1, len(R)):
            m = R[i]["d"][:7]
            out[m] = (1 + out.get(m, 0.0)) * (1 + R[i]["pnl"] / R[i - 1]["nav"]) - 1
        return [{"m": m, "ret": r} for m, r in sorted(out.items())]

    def _alerts(self, pods):
        a = []
        for p in pods:
            if p["linked"]:
                continue
            if p["status"] != "ok":
                a.append(["no", f"{p['name']}: " + ("locked at the −10% stop" if p["status"] == "locked" else "limits halved at the −5% stop") + f" (drawdown {p['dd']:.1%})"])
            if p["gross"] > p["gross_limit"]:
                a.append(["wa", f"{p['name']}: gross ${p['gross']:,.0f} is over the ${p['gross_limit']:,.0f} limit"])
            if abs(p["net"]) > p["net_limit"]:
                a.append(["wa", f"{p['name']}: net {_sd(p['net'])} is over the ±${p['net_limit']:,.0f} limit"])
            if p["var99"] > p["var_limit"]:
                a.append(["wa", f"{p['name']}: VaR ${p['var99']:,.0f} is over the ${p['var_limit']:,.0f} limit"])
            for s in self.S["pos"][p["id"]]:
                if any(r["sym"] == s for r in self.S["restricted"]):
                    a.append(["no", f"{p['name']} holds {s}, which is on the restricted list"])
        w = len(self.S["orders"])
        if w:
            a.append(["nu", f"{w} order{'s' if w > 1 else ''} waiting to fill"])
        today = self._today()
        for i in self.S["ideas"]:
            if i["status"] in ("Live", "Approved") and i.get("cdate"):
                try:
                    days = (datetime.strptime(i["cdate"], "%Y-%m-%d") - datetime.strptime(today, "%Y-%m-%d")).days
                except ValueError:
                    continue
                if 0 <= days <= 7:
                    a.append(["nu", f"{i['sym']} catalyst in {days} day{'' if days == 1 else 's'}: {i['catalyst']}"])
        for i in self.S["ideas"]:
            if i["status"] == "Live" and i["sym"] in self.px:
                px, sg = self.px[i["sym"]], 1 if i["dir"] == "Long" else -1
                if (px - i["stop"]) * sg <= 0:
                    a.append(["no", f"{i['sym']} is through its stop ({i['stop']:,.2f}). The pitch said this proves it wrong: close it."])
                elif (px - i["target"]) * sg >= 0:
                    a.append(["nu", f"{i['sym']} reached its target ({i['target']:,.2f}). Take the gain or write a new pitch."])
        pend = sum(i["status"] == "Pitched" for i in self.S["ideas"])
        if pend:
            a.append(["nu", f"{pend} pitch{'es' if pend > 1 else ''} waiting for your decision"])
        return a

    def snapshot(self, fresh=True):
        with self._lock:
            if fresh:
                self.refresh()
            if not self.px:
                return {"ready": False, "error": self.error or "No prices yet.", "source": self.source.name}
            S, nv, R = self.S, self.nav(), self.S["recs"]
            prev_nav = R[-2]["nav"] if len(R) > 1 else START
            last_pods = (R[-2].get("pods") or {}) if len(R) > 1 else {}
            pods = []
            for p in PODS:
                i, st = p["id"], S["st"][p["id"]]
                e, status = self.expo(i), self.status(i)
                hc, pl = (.5 if status == "reduced" else 1.0), self.pod_pnl(i)
                pods.append({**{k: p[k] for k in ("id", "name", "pm", "style", "grossX", "netMax", "nameMax", "varMax")}, "linked": False,
                             "cap": st["cap"], "pnl": pl, "day": pl - last_pods.get(i, 0.0), "real": st["real"], "fees": st["fees"], "carry": st.get("carry", 0.0), "beta": e["beta"],
                             "open": pl - st["real"] + st["fees"], "gross": e["gross"], "net": e["net"], "dd": self.pod_dd(i), "status": status,
                             "sharpe": self.pod_sharpe(i), "var99": self.hvar(self.pos_map(i))["v99"], "var_limit": p["varMax"] * st["cap"] * hc,
                             "gross_limit": p["grossX"] * st["cap"] * hc, "net_limit": p["netMax"] * st["cap"], "npos": len(S["pos"][i])})
            k = self._linked()
            if k:
                pods.append({"id": "pm", "name": "Prediction markets", "pm": "Carson (CIO)", "linked": True, "cap": k["cap"], "pnl": k["pnl"],
                             "style": "The Kalshi paper book from the Terminal's Paper book tab, shown here as its own pod", "status": "ok",
                             "day": 0.0, "real": 0.0, "fees": 0.0, "carry": 0.0, "beta": 0.0, "open": k["pnl"], "gross": 0.0, "net": 0.0, "dd": 0.0, "sharpe": 0.0,
                             "var99": 0.0, "var_limit": 0.0, "gross_limit": 0.0, "net_limit": 0.0, "npos": 0})
            m, e = self.pos_map(), self.expo()
            positions = []
            for p in PODS:
                for s, x in S["pos"][p["id"]].items():
                    px, pc = self.px.get(s, x["avg"]), self._prev_close(s) if s in self.hist else x["avg"]
                    pl = x["q"] * (px - x["avg"])
                    positions.append({"pod": p["id"], "sym": s, "q": x["q"], "avg": x["avg"], "last": px, "notional": x["q"] * px, "pnl": pl,
                                      "pct": pl / abs(x["q"] * x["avg"]) if x["avg"] else 0.0, "day_move": px / pc - 1, "day_pnl": x["q"] * (px - pc)})
            prices = []
            for s in SYMS:
                if s not in self.px:
                    continue
                r = self.rets(s)[-20:]
                mu = sum(r) / len(r) if r else 0.0
                v20 = math.sqrt(sum((x - mu) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252) if len(r) > 1 else 0.0
                prices.append({"sym": s, "name": U[s][1], "sector": U[s][3], "last": self.px[s], "day": self.px[s] / self._prev_close(s) - 1, "vol20": v20})
            st = self.stats()
            month = self._today()[:7]
            base = next((x["nav"] for x in reversed(R) if x["d"][:7] != month), START)
            mg = sum(x["nav"] * .02 / 252 for x in R)
            inc = max(0.0, nv - START - mg) * .2
            live = {(i["pod"], i["sym"]) for i in S["ideas"] if i["status"] in ("Live", "Approved")}
            live |= {(st["pod"], s) for st in STRATEGIES if S["auto"].get(st["id"], {}).get("on") for s in st["universe"]}
            orphans = sum((p["id"], s) not in live for p in PODS for s in S["pos"][p["id"]])
            locked = sum(p["status"] == "locked" for p in pods)
            gates = [["Six months of paper record (126 trading days)", st["n"] >= 126, f"{st['n']} of 126 days"],
                     ["Sharpe ratio above 1.0", st["n"] >= 126 and st["sharpe"] >= 1, f"{st['sharpe']:.2f}"],
                     ["Max drawdown smaller than 10%", st["mdd"] > -.10, f"{st['mdd']:.1%}"],
                     ["No pod currently locked", not locked, f"{locked} locked"],
                     ["Every live position has a written pitch or a tested strategy", orphans == 0, f"{orphans} positions without one"],
                     ["Every order pre-cleared", True, "Enforced on the server"]]
            return {
                "ready": True, "asof": self._stamp(), "market_open": self.market_open(), "source": self.source.name, "error": self.error, "price_age_s": int(self.clock() - self.last_ok),
                "start": START, "nav": nv, "day_pnl": nv - prev_nav, "prev_nav": prev_nav, "mtd": nv - base, "stats": st, "expo": e,
                "var": self.hvar(m), "fnames": FNAME, "firm_gross_x": FIRM_GROSS_X, "pods": pods,
                "reserve": START - sum(S["st"][p["id"]]["cap"] for p in PODS), "positions": positions, "orders": S["orders"],
                "fills": S["fills"][:40], "clear": S["clear"][:60], "prices": prices,
                "stress": [{"n": sc["n"], "d": sc["d"], "firm": self.scen_pnl(sc, m), "pods": {p["id"]: self.scen_pnl(sc, self.pos_map(p["id"])) for p in PODS}} for sc in SCEN],
                "top": sorted(m.items(), key=lambda x: -abs(x[1]))[:8],
                "liq": sorted(((s, abs(n) / (.2 * self.adv[s])) for s, n in m.items() if self.adv.get(s)), key=lambda x: -x[1])[:6],
                "recs": [{"d": x["d"], "nav": x["nav"], "pnl": x["pnl"], "beta": x["beta"]} for x in R],
                "ideas": [self._idea_view(i) for i in S["ideas"]], "scorecard": self.scorecard(), "months": self.months(),
                "record": self.record_check(), "corr": self.correlations(), "strategies": self._strategy_view(), "allocation": self.allocation(), "restricted": S["restricted"], "mnpi": S["mnpi"], "log": S["log"][:30],
                "alerts": self._alerts(pods), "gates": gates, "fees": {"mgmt": mg, "inc": inc, "net": nv - START - mg - inc},
                "symbols": [{"sym": s, "name": U[s][1]} for s in SYMS if s in self.px]}

    def report(self, fresh=True):
        """The end-of-day note a risk officer would hand the principal, as Markdown."""
        s = self.snapshot(fresh)
        if not s.get("ready"):
            return "No prices, so no report."
        R, nv = s["recs"], s["nav"]
        beta_pnl = R[-1]["beta"] if R else 0.0
        today = self._today()
        fills = [f for f in self.S["fills"] if f["t"][:10] == today]
        L = [f"# Kil Capital pod fund: {today}", "",
             f"Paper money on real prices ({s['source']}). Written {s['asof']} New York time.", "",
             "## Firm", "",
             f"- NAV **${nv:,.0f}** ({nv / START - 1:+.2%} since start)",
             f"- Day P&L **{_sd(s['day_pnl'])}** ({s['day_pnl'] / s['prev_nav']:+.2%}): {_sd(beta_pnl)} from market beta, {_sd(s['day_pnl'] - beta_pnl)} alpha",
             f"- Gross {s['expo']['gross'] / nv:.0%} of NAV, net {s['expo']['net'] / nv:+.0%}, beta {s['expo']['beta'] / nv:.2f}",
             f"- Value at risk (1 day, 99%): ${s['var']['v99']:,.0f} ({s['var']['v99'] / nv:.2%} of NAV)", "",
             "## Needs a decision", ""]
        L += [f"- {a[1]}" for a in s["alerts"]] or ["- Nothing is over a limit and no decisions are waiting."]
        L += ["", "## Pods", "", "| Pod | Capital | P&L | Day | Gross | Net | Drawdown | Status |", "|---|---:|---:|---:|---:|---:|---:|---|"]
        for p in s["pods"]:
            if p["linked"]:
                L.append(f"| {p['name']} (Kalshi paper book) | ${p['cap']:,.0f} | {_sd(p['pnl'])} | | | | | |")
            else:
                c = p["cap"] or 1.0
                L.append(f"| {p['name']} | ${p['cap']:,.0f} | {_sd(p['pnl'])} | {_sd(p['day'])} | {p['gross'] / c:.0%} | {p['net'] / c:+.0%} | {p['dd']:.1%} | "
                         + {"ok": "Trading", "reduced": "Limits halved", "locked": "Locked"}[p["status"]] + " |")
        mov = sorted(s["positions"], key=lambda x: -abs(x["day_pnl"]))[:5]
        L += ["", "## Biggest moves", ""] + ([f"- {m['sym']}: {m['day_move']:+.2%}, {_sd(m['day_pnl'])}" for m in mov] or ["- The book is flat."])
        L += ["", "## Trades today", ""] + ([f"- {f['t'][11:]} {f['side']} {f['qty']:g} {f['sym']} at {f['px']:,.2f} ({POD[f['pod']]['name']}): {f['note'] or 'no reason given'}" for f in fills] or ["- None."])
        worst = min(s["stress"], key=lambda x: x["firm"])
        L += ["", "## Worst stress scenario", "", f"- {worst['n']} ({worst['d']}): {_sd(worst['firm'])}, {worst['firm'] / nv:+.1%} of NAV", ""]
        return "\n".join(L)
