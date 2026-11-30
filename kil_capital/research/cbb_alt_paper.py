"""CBB alt-spread lag PAPER tracker (record-only: places no orders, reads no keys).

Hypothesis (quant_discovery WS2): Kalshi's college-basketball alt-spread ladder (KXNCAAMBSPREAD, "X wins by over
N.5") lags the DraftKings spread. Price every strike off the DK line with a Student-t on (side margin - DK expected
margin), frozen 2026-11-30 09:10 CT on 122,844 games (df 17.67, scale 10.27) and never refit on forward data. A
paper signal is a side whose fair chance beats Kalshi's ask by 5c+ after the taker fee, with $10+ resting at that
ask. Strikes within 6 points of the DK line are HIGH-PRIORITY (the slice that carried the backtest; post-hoc, so it
has to prove itself forward), the rest FAR.

Backtest: 93 bets, 75.3% won, +16.5% ROI (90% CI +2.7% to +30.5%), positive in both halves, not significant after
multiple-testing correction. Pre-registered pass bar: 200+ graded paper bets with ROI > 0 after fees and CLV > 0.

One paper bet per ticker and side (the first signal), $10 of contracts at the ask. Graded on Kalshi's settlement.
CLV = our side's last Kalshi mid seen before tip minus the entry price. The ledger lives in the persisted data dir
(the `state` branch in GitHub Actions), so it keeps growing run after run.
"""
from __future__ import annotations

import difflib
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

log = logging.getLogger("kil.cbb_alt")

SERIES = "KXNCAAMBSPREAD"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard"
ET, CT = ZoneInfo("America/New_York"), ZoneInfo("America/Chicago")
T_DF, T_SCALE = 17.671024114520048, 10.269126236382455   # frozen model, do not refit during the forward test
FROZEN_AT = "2026-11-30T09:10:03-06:00"
EDGE = float(os.environ.get("KIL_CBB_ALT_EDGE", "0.05"))           # after-fee edge to log a paper bet
MIN_DEPTH = float(os.environ.get("KIL_CBB_ALT_DEPTH", "10"))       # $ resting at the ask
NEAR_PTS = 6.0                                                     # HIGH-PRIORITY if |strike - DK line| <= 6
HOURS = float(os.environ.get("KIL_CBB_ALT_HOURS", "6"))            # scan games tipping within this many hours
EVERY = float(os.environ.get("KIL_CBB_ALT_EVERY", "1800"))         # seconds between scans (the dashboard loops ~minutes)
PASS_N = 200
STAKE = 10.0
FILE = "cbb_alt_paper.json"
SEED = Path(__file__).with_name("seed") / "cbb_alt_paper_seed.json"
STATUS = "PAPER"


# ---------- money / model ----------
def fee(price: float, count: int) -> float:
    """Kalshi taker fee for one order: 0.07 x C x P x (1-P), rounded up to the cent."""
    return math.ceil(round(0.07 * count * price * (1 - price) * 100, 6)) / 100


def contracts(price: float) -> int:
    return max(1, int(STAKE / price))


def t_sf(x: float) -> float:
    """P(T > x) for the frozen Student-t (loc 0)."""
    from scipy import stats   # scipy ships with scikit-learn (requirements.txt)
    return float(stats.t.sf(x / T_SCALE, T_DF))


def fair_cover(mu_side: float, strike: float) -> float:
    """Chance the side wins by more than `strike` when the DK line expects it to win by `mu_side`."""
    return t_sf(strike - mu_side)


def edge_after_fee(fair: float, price: float) -> float:
    c = contracts(price)
    return fair - price - fee(price, c) / c


# ---------- ESPN ----------
def espn_games(http: httpx.Client, day) -> list[dict]:
    r = http.get(ESPN, params={"groups": "50", "limit": "500", "dates": day.strftime("%Y%m%d")})
    r.raise_for_status()
    out = []
    for ev in r.json().get("events", []):
        c = ev["competitions"][0]
        t = {x["homeAway"]: x for x in c["competitors"]}
        od = next((o for o in (c.get("odds") or []) if o.get("spread") is not None), None)

        def names(x):
            return {x["team"].get(k) for k in ("location", "shortDisplayName", "displayName", "name", "abbreviation",
                                               "nickname") if x["team"].get(k)}
        out.append({"id": ev["id"], "start": ev["date"], "state": c["status"]["type"]["state"],
                    "home": names(t["home"]), "away": names(t["away"]),
                    "home_name": t["home"]["team"].get("shortDisplayName") or t["home"]["team"].get("location"),
                    "away_name": t["away"]["team"].get("shortDisplayName") or t["away"]["team"].get("location"),
                    "home_spread": None if not od else float(od["spread"]),
                    "provider": None if not od else (od.get("provider") or {}).get("name")})
    return out


# ---------- matching Kalshi events to ESPN games ----------
def norm(s: str) -> str:
    s = (s or "").lower().replace("&", " and ").replace("state", "st").replace("saint", "st")
    return re.sub(r"[^a-z0-9 ]", "", s).strip()


def sim(a: str, names) -> float:
    return max((difflib.SequenceMatcher(None, norm(a), norm(n)).ratio() for n in names), default=0.0)


RULE = re.compile(r"in the (.+?) vs (.+?) men's college basketball game")


def match(markets: list[dict], games: list[dict]):
    """Pin one Kalshi event (its markets) to an ESPN game via the team names in the contract rules."""
    m = RULE.search(markets[0].get("rules_primary", "") or "")
    if not m:
        return None, None
    a, b = m.group(1), m.group(2)
    best = None
    for g in games:
        sc = max(sim(a, g["away"]) + sim(b, g["home"]), sim(a, g["home"]) + sim(b, g["away"]))
        if best is None or sc > best[0]:
            best = (sc, g)
    return (best[1], best[0]) if best and best[0] >= 1.5 else (None, best[0] if best else None)


def side_of(mk: dict, g: dict) -> str | None:
    team = (mk.get("yes_sub_title") or mk.get("title") or "").split(" wins by")[0]
    h, a = sim(team, g["home"]), sim(team, g["away"])
    return ("home" if h > a else "away") if max(h, a) >= 0.75 and abs(h - a) > 0.05 else None


def _f(x):
    try:
        return None if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return None


def _quote(mk: dict) -> dict:
    """Top of book from the market listing: buying NO hits the YES bid, so its depth is the YES bid size."""
    yb, ya = _f(mk.get("yes_bid_dollars")), _f(mk.get("yes_ask_dollars"))
    return {"yes_bid": yb, "yes_ask": ya, "yes_bid_size": _f(mk.get("yes_bid_size_fp", mk.get("yes_bid_size"))),
            "yes_ask_size": _f(mk.get("yes_ask_size_fp", mk.get("yes_ask_size")))}


def _book_top(public, ticker: str) -> dict | None:
    """Fallback when the listing has no sizes: read the order book (either response shape)."""
    try:
        d = public.get(f"/markets/{ticker}/orderbook", {"depth": 3}, ttl=1)
    except Exception:
        return None
    ob = d.get("orderbook_fp") or d.get("orderbook") or {}

    def lvl(key):
        rows = [(float(p), float(q)) for p, q in (ob.get(f"{key}_dollars") or [])]
        if not rows and ob.get(key):
            rows = [(float(p) / 100, float(q)) for p, q in ob[key]]
        return max(rows) if rows else (None, None)
    yb, nb = lvl("yes"), lvl("no")
    return {"yes_bid": yb[0], "yes_bid_size": yb[1], "yes_ask": None if nb[0] is None else round(1 - nb[0], 4),
            "yes_ask_size": nb[1]}


def _side_quote(q: dict, bet: str):
    """(price, contracts resting) for buying `bet` from a YES-side quote."""
    if bet == "yes":
        return q.get("yes_ask"), q.get("yes_ask_size")
    return (None if q.get("yes_bid") is None else round(1 - q["yes_bid"], 4)), q.get("yes_bid_size")


def _side_mid(q: dict, bet: str):
    if not q.get("yes_bid") or not q.get("yes_ask"):
        return None
    m = (q["yes_bid"] + q["yes_ask"]) / 2
    return round(m if bet == "yes" else 1 - m, 4)


# ---------- the tracker ----------
class CbbAltPaper:
    def __init__(self, public, data_dir: Path, http: httpx.Client | None = None, now=None):
        self.pub, self.dir = public, Path(data_dir)
        self.http = http or httpx.Client(timeout=15, headers={"User-Agent": "kil-capital-research (read-only)"})
        self.now = now or time.time
        self.path = self.dir / FILE
        self.st = self._load()

    def _load(self) -> dict:
        for p in (self.path, SEED):
            try:
                st = json.loads(p.read_text())
                st.setdefault("signals", {})
                st.setdefault("runs", [])
                return st
            except (OSError, ValueError):
                continue
        return {"signals": {}, "runs": []}

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.st, indent=1))
        tmp.replace(self.path)

    # -- scan --
    def _markets(self) -> list[dict]:
        out, cursor = [], None
        for _ in range(4):
            ms, cursor = self.pub.markets(status="open", series_ticker=SERIES, limit=1000, cursor=cursor)
            out += ms
            if not cursor:
                break
        return out

    def scan(self) -> dict:
        t0 = self.now()
        now = datetime.fromtimestamp(t0, timezone.utc)
        games = []
        for d in sorted({now.astimezone(ET).date(), (now + timedelta(hours=HOURS)).astimezone(ET).date()}):
            games += espn_games(self.http, d)
        upcoming = [g for g in games if g["state"] == "pre"]
        mks = self._markets()
        byev: dict = {}
        for m in mks:
            byev.setdefault(m.get("event_ticker"), []).append(m)
        stats = {"ts": t0, "espn_games": len(upcoming), "with_dk_line": sum(g["home_spread"] is not None for g in upcoming),
                 "kalshi_events": len(byev), "matched": 0, "strikes_checked": 0, "candidates": 0, "signals_new": 0}
        today = []
        sig = self.st["signals"]
        for ev, ms in byev.items():
            g, sc = match(ms, upcoming)
            if not g:
                continue
            stats["matched"] += 1
            if g["home_spread"] is None:
                continue
            start = datetime.fromisoformat(g["start"].replace("Z", "+00:00"))
            hrs = (start - now).total_seconds() / 3600
            for mk in ms:
                side = side_of(mk, g)
                s = _f(mk.get("floor_strike"))
                if side is None or s is None:
                    continue
                q = _quote(mk)
                for bet in ("yes", "no"):          # CLV: keep the latest pre-tip mid on every open paper bet
                    k = f"{mk['ticker']}|{bet}"
                    if k in sig and sig[k].get("result") is None and hrs > 0:
                        cm = _side_mid(q, bet)
                        if cm is not None:
                            sig[k]["close_mid_side"], sig[k]["close_ts"] = cm, t0
                if not 0 < hrs <= HOURS:
                    continue
                mu = -g["home_spread"] if side == "home" else g["home_spread"]
                p = fair_cover(mu, s)
                stats["strikes_checked"] += 1
                for bet, fair in (("yes", p), ("no", 1 - p)):
                    price, size = _side_quote(q, bet)
                    if price is None or not 0.03 <= price <= 0.97:
                        continue
                    ev_ = edge_after_fee(fair, price)
                    if ev_ < EDGE:
                        continue
                    if size is None:              # listing without sizes: confirm on the book
                        ob = _book_top(self.pub, mk["ticker"])
                        if ob:
                            price, size = _side_quote(ob, bet)
                            if price is None or not 0.03 <= price <= 0.97:
                                continue
                            ev_ = edge_after_fee(fair, price)
                    stats["candidates"] += 1
                    depth = None if size is None else round(size * price, 2)
                    if ev_ < EDGE or depth is None or depth < MIN_DEPTH:
                        continue
                    dist = round(abs(s - mu), 2)
                    team = g["home_name"] if side == "home" else g["away_name"]
                    rec = {"key": f"{mk['ticker']}|{bet}", "ts": t0, "espn_id": g["id"], "start": g["start"],
                           "matchup": f"{g['away_name']} @ {g['home_name']}", "event": ev, "ticker": mk["ticker"],
                           "team": team, "team_side": side, "bet": bet, "strike": s,
                           "label": f"{team} {'wins' if bet == 'yes' else 'does NOT win'} by over {s:g}",
                           "dk_home_spread": g["home_spread"], "mu_side": mu, "dist_from_line": dist,
                           "priority": "HIGH-PRIORITY" if dist <= NEAR_PTS else "FAR",
                           "fair": round(fair, 4), "price": price, "fee_per_contract": round(fee(price, contracts(price)) / contracts(price), 4),
                           "edge_after_fee": round(ev_, 4), "depth_contracts": size, "depth_usd": depth,
                           "hours_to_tip": round(hrs, 2), "match_score": round(sc, 2)}
                    today.append(rec)
                    if rec["key"] not in sig:     # one paper bet per ticker and side: the first signal
                        sig[rec["key"]] = {**rec, "result": None}
                        stats["signals_new"] += 1
        today.sort(key=lambda r: (r["priority"] != "HIGH-PRIORITY", -r["edge_after_fee"]))
        self.st["today"] = today
        self.st["last_scan"] = t0
        self.st["runs"] = (self.st["runs"] + [stats])[-48:]
        return stats

    # -- grade --
    def grade(self, max_calls: int = 40) -> int:
        t0, n = self.now(), 0
        for k, r in self.st["signals"].items():
            if r.get("result") is not None or max_calls <= 0:
                continue
            try:
                start = datetime.fromisoformat(r["start"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError):
                continue
            if t0 < start + 2.5 * 3600:         # a CBB game takes ~2h; settlement follows
                continue
            max_calls -= 1
            m = self.pub.market(r["ticker"]) or {}
            res = m.get("result")
            if res not in ("yes", "no"):
                if m.get("status") in ("finalized", "settled") and not res:
                    r.update(result="void", graded_ts=t0)
                continue
            win = (res == "yes") == (r["bet"] == "yes")
            P = r["price"]
            C = contracts(P)
            f = fee(P, C)
            pnl = (C * (1 - P) if win else -C * P) - f
            cm = r.get("close_mid_side")
            r.update(result=res, win=win, contracts=C, cost=round(C * P + f, 4), pnl=round(pnl, 4),
                     clv=None if cm is None else round(cm - P, 4), graded_ts=t0)
            n += 1
        return n

    def run(self, force: bool = False) -> dict:
        err = None
        due = force or self.now() - float(self.st.get("last_run") or 0) >= EVERY
        if due:
            self.st["last_run"] = self.now()
            try:
                self.scan()
            except Exception as e:   # rate limits / outages: keep the ledger, try again next run
                err = f"scan: {type(e).__name__}: {str(e)[:160]}"
            try:
                self.grade()
            except Exception as e:
                err = (err + "; " if err else "") + f"grade: {type(e).__name__}: {str(e)[:160]}"
            self.st["last_error"] = err
            try:
                self.save()
            except OSError as e:
                err = f"save: {e}"
        return self.summary()

    # -- payload --
    def summary(self) -> dict:
        sig = list(self.st["signals"].values())
        G = [r for r in sig if r.get("result") in ("yes", "no")]
        cost, pnl = sum(r["cost"] for r in G), sum(r["pnl"] for r in G)
        cl = [r["clv"] for r in G if r.get("clv") is not None]
        wins = sum(bool(r["win"]) for r in G)

        def split(pri):
            g = [r for r in G if r.get("priority") == pri]
            c = sum(r["cost"] for r in g)
            return {"n": len(g), "wins": sum(bool(r["win"]) for r in g),
                    "roi": round(sum(r["pnl"] for r in g) / c, 4) if c else None}
        t0 = self.now()
        open_ = [r for r in sig if r.get("result") is None]
        today_ct = datetime.fromtimestamp(t0, CT).date()

        def is_today(r):
            try:
                return datetime.fromisoformat(r["start"].replace("Z", "+00:00")).astimezone(CT).date() == today_ct
            except (KeyError, ValueError):
                return False
        active = {r["key"]: r for r in self.st.get("today", [])}
        for r in open_:
            if is_today(r) and r["key"] not in active:
                active[r["key"]] = {**r, "live": False}
        act = sorted(active.values(), key=lambda r: (r.get("priority") != "HIGH-PRIORITY", r.get("start", "")))
        roi = round(pnl / cost, 4) if cost else None
        avg_clv = round(sum(cl) / len(cl), 4) if cl else None
        return {
            "status": STATUS, "name": "CBB Alt-Spread Lag", "series": SERIES,
            "rule": f"Buy a KXNCAAMBSPREAD strike when the Student-t fair price off the DraftKings spread beats Kalshi's ask by "
                    f"{round(EDGE * 100)}c+ after the taker fee with ${MIN_DEPTH:g}+ resting at the ask. Within {NEAR_PTS:g} pts of the DK line = HIGH-PRIORITY.",
            "model": {"dist": "student_t", "df": round(T_DF, 3), "scale": round(T_SCALE, 3), "frozen_at": FROZEN_AT},
            "edge_min": EDGE, "depth_min": MIN_DEPTH, "near_pts": NEAR_PTS, "stake": STAKE,
            "backtest": {"n": 93, "win_rate": 0.753, "roi": 0.165, "ci90": [0.027, 0.305]},
            "n_signals": len(sig), "n_open": len(open_), "n_graded": len(G), "wins": wins,
            "win_rate": round(wins / len(G), 4) if G else None, "cost": round(cost, 2), "pnl": round(pnl, 2), "roi": roi,
            "avg_clv": avg_clv, "clv_n": len(cl), "clv_pos_share": round(sum(c > 0 for c in cl) / len(cl), 3) if cl else None,
            "by_priority": {"HIGH-PRIORITY": split("HIGH-PRIORITY"), "FAR": split("FAR")},
            "pass_bar": {"need": PASS_N, "n": len(G), "progress": round(min(1.0, len(G) / PASS_N), 4),
                         "roi_ok": bool(roi and roi > 0), "clv_ok": bool(avg_clv and avg_clv > 0),
                         "passed": bool(len(G) >= PASS_N and roi and roi > 0 and avg_clv and avg_clv > 0)},
            "active": act[:40],
            "recent": sorted(G, key=lambda r: -(r.get("graded_ts") or 0))[:15],
            "last_scan": self.st.get("last_scan"), "last_run": self.st.get("last_run"),
            "last_error": self.st.get("last_error"), "scan_every_s": EVERY, "window_h": HOURS,
            "last_stats": (self.st.get("runs") or [None])[-1],
        }


def run(public, data_dir: Path, http: httpx.Client | None = None, force: bool = False) -> dict:
    """Publisher entry point. Never raises: a failure returns the last saved summary plus the error."""
    try:
        return CbbAltPaper(public, data_dir, http).run(force=force)
    except Exception as e:  # pragma: no cover - last-resort guard
        return {"status": STATUS, "name": "CBB Alt-Spread Lag", "last_error": f"{type(e).__name__}: {e}",
                "n_graded": 0, "pass_bar": {"need": PASS_N, "n": 0, "progress": 0}, "active": [], "recent": []}
