"""NFL 15+ mph wind-under SCANNER (read-only: places no orders, reads no keys).

Evidence: kil-cap LINE_SYSTEMS (15+ mph unders 55.4% on 267 out-of-sample games, +5.8% at -110) and the Fourth &
Value pre-registered study (unders 56-57%, +8.0% at closing prices, 2016-25). Books move totals ~1 pt for a ~3 pt
scoring drop. For every NFL game in the next week: kickoff-hour wind from Open-Meteo (NWS hourly as fallback, both
free and keyless), roof type, the DraftKings total (ESPN), and the Kalshi Under (= NO on KXNFLTOTAL "Over X.5")
nearest the DK total: taker ask, top-of-book depth, maker bid and after-fee breakeven. Open-air games at 15+ mph
are flagged; retractable roofs are listed but never flagged (the roof usually closes in bad weather).
"""
from __future__ import annotations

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

log = logging.getLogger("kil.nfl_wind")

SERIES = "KXNFLTOTAL"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
ET, CT = ZoneInfo("America/New_York"), ZoneInfo("America/Chicago")
WIND = float(os.environ.get("KIL_NFL_WIND_MPH", "15"))
DAYS = int(os.environ.get("KIL_NFL_WIND_DAYS", "7"))
EVERY = float(os.environ.get("KIL_NFL_WIND_EVERY", "3600"))
WX_BUDGET_S = 60.0                     # stop calling weather APIs after this long; the rest show "no forecast"
FILE = "nfl_wind.json"
STATUS = "SCANNER"
STAKE = 10.0
# Stadium coordinates (city-level is enough for a wind forecast) and roof: open / dome / retractable.
STAD = {"Highmark Stadium": (42.774, -78.787, "open"), "Gillette Stadium": (42.091, -71.264, "open"),
        "MetLife Stadium": (40.814, -74.074, "open"), "Hard Rock Stadium": (25.958, -80.239, "open"),
        "M&T Bank Stadium": (39.278, -76.623, "open"), "Paycor Stadium": (39.095, -84.516, "open"),
        "Huntington Bank Field": (41.506, -81.700, "open"), "Cleveland Browns Stadium": (41.506, -81.700, "open"),
        "Acrisure Stadium": (40.447, -80.016, "open"), "NRG Stadium": (29.685, -95.411, "retractable"),
        "Reliant Stadium": (29.685, -95.411, "retractable"), "Lucas Oil Stadium": (39.760, -86.164, "retractable"),
        "EverBank Stadium": (30.324, -81.637, "open"), "Nissan Stadium": (36.166, -86.771, "open"),
        "Empower Field at Mile High": (39.744, -105.020, "open"), "GEHA Field at Arrowhead Stadium": (39.049, -94.484, "open"),
        "Arrowhead Stadium": (39.049, -94.484, "open"), "Allegiant Stadium": (36.091, -115.184, "dome"),
        "SoFi Stadium": (33.953, -118.339, "dome"), "AT&T Stadium": (32.748, -97.093, "retractable"),
        "Lincoln Financial Field": (39.901, -75.168, "open"), "Northwest Stadium": (38.908, -76.864, "open"),
        "Soldier Field": (41.862, -87.617, "open"), "Ford Field": (42.340, -83.046, "dome"),
        "Lambeau Field": (44.501, -88.062, "open"), "U.S. Bank Stadium": (44.974, -93.258, "dome"),
        "Mercedes-Benz Stadium": (33.755, -84.401, "retractable"), "Bank of America Stadium": (35.226, -80.853, "open"),
        "Caesars Superdome": (29.951, -90.081, "dome"), "Raymond James Stadium": (27.976, -82.503, "open"),
        "State Farm Stadium": (33.528, -112.263, "retractable"), "Levi's Stadium": (37.403, -121.970, "open"),
        "Lumen Field": (47.595, -122.332, "open")}
ALI = {"JAC": "JAX", "LAR": "LA", "WSH": "WAS"}   # ESPN -> Kalshi abbreviations


def fee(price: float, count: int, maker: bool = False) -> float:
    return math.ceil(round((0.0175 if maker else 0.07) * count * price * (1 - price) * 100, 6)) / 100


def breakeven(price: float | None, maker: bool = False) -> float | None:
    if price is None or not 0 < price < 1:
        return None
    c = max(1, int(STAKE / price))
    return round(price + fee(price, c, maker) / c, 4)


def _f(x):
    try:
        return None if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return None


def kalshi_codes(start: datetime, away: str, home: str) -> set:
    """KXNFLTOTAL-<YYMONDD><AWAY><HOME>, with ESPN/Kalshi abbreviation aliases."""
    code = start.astimezone(ET).strftime("%y%b%d").upper()
    rev = {v: k for k, v in ALI.items()}
    aw = {away, ALI.get(away, away), rev.get(away, away)}
    hm = {home, ALI.get(home, home), rev.get(home, home)}
    return {code + a + h for a in aw for h in hm}


def under_quote(m: dict) -> dict:
    """Under = NO on 'Over X.5': its ask is 1 - YES bid (depth = YES bid size), its bid is 1 - YES ask."""
    yb, ya = _f(m.get("yes_bid_dollars")), _f(m.get("yes_ask_dollars"))
    size = _f(m.get("yes_bid_size_fp", m.get("yes_bid_size")))
    ask = None if yb is None or yb <= 0 else round(1 - yb, 4)
    bid = None if ya is None or ya >= 1 else round(1 - ya, 4)
    return {"strike": _f(m.get("floor_strike")), "ticker": m.get("ticker"), "under_ask": ask, "under_bid": bid,
            "depth_contracts": size, "depth_usd": None if size is None or ask is None else round(size * ask, 2),
            "taker_breakeven": breakeven(ask), "maker_breakeven": breakeven(bid, maker=True)}


def pick_strike(ms: list[dict], dk_total: float | None) -> dict | None:
    """The Kalshi total strike nearest the DK total (else the one priced nearest 50c)."""
    def mid(m):
        b, a = _f(m.get("yes_bid_dollars")), _f(m.get("yes_ask_dollars"))
        return (b + a) / 2 if b and a else None
    q = [m for m in ms if mid(m) is not None and _f(m.get("floor_strike")) is not None]
    if not q:
        return None
    if dk_total is not None:
        return min(q, key=lambda m: (abs(_f(m["floor_strike"]) - dk_total), abs(mid(m) - 0.5)))
    return min(q, key=lambda m: abs(mid(m) - 0.5))


class NflWind:
    def __init__(self, public, data_dir: Path, http: httpx.Client | None = None, now=None):
        self.pub, self.dir = public, Path(data_dir)
        self.http = http or httpx.Client(timeout=12, headers={"User-Agent": "kil-capital-research (read-only)"})
        self.now = now or time.time
        self.path = self.dir / FILE
        try:
            self.st = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.st = {}
        self.st.setdefault("history", {})

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.st, indent=1))
        tmp.replace(self.path)

    # -- weather --
    def _open_meteo(self, lat, lon, t: datetime) -> dict | None:
        r = self.http.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": lat, "longitude": lon, "hourly": "wind_speed_10m,wind_gusts_10m,temperature_2m,precipitation_probability",
            "wind_speed_unit": "mph", "temperature_unit": "fahrenheit", "timezone": "UTC", "forecast_days": 16})
        r.raise_for_status()
        H = r.json()["hourly"]
        tt = [datetime.fromisoformat(x).replace(tzinfo=timezone.utc) for x in H["time"]]
        i = min(range(len(tt)), key=lambda k: abs((tt[k] - t).total_seconds()))
        if abs((tt[i] - t).total_seconds()) > 5400:
            return None
        w = [H["wind_speed_10m"][j] for j in range(i, min(len(tt), i + 4)) if H["wind_speed_10m"][j] is not None]
        return {"wind_mph": H["wind_speed_10m"][i], "wind_avg_3h": round(sum(w) / len(w), 1) if w else None,
                "gust_mph": H["wind_gusts_10m"][i], "temp_f": H["temperature_2m"][i],
                "precip_pct": H["precipitation_probability"][i], "wx_source": "Open-Meteo"}

    def _nws(self, lat, lon, t: datetime) -> dict | None:
        p = self.http.get(f"https://api.weather.gov/points/{lat:.4f},{lon:.4f}")
        p.raise_for_status()
        h = self.http.get(p.json()["properties"]["forecastHourly"])
        h.raise_for_status()
        H = h.json()["properties"]["periods"]
        best = min(H, key=lambda x: abs((datetime.fromisoformat(x["startTime"]) - t).total_seconds()))
        if abs((datetime.fromisoformat(best["startTime"]) - t).total_seconds()) > 5400:
            return None
        mph = float(re.findall(r"\d+", best["windSpeed"])[-1])
        return {"wind_mph": mph, "wind_avg_3h": None, "gust_mph": None, "temp_f": best.get("temperature"),
                "precip_pct": (best.get("probabilityOfPrecipitation") or {}).get("value"), "wx_source": "NWS"}

    def weather(self, lat, lon, t: datetime) -> dict:
        try:
            wx = self._open_meteo(lat, lon, t)
            if wx and wx.get("wind_mph") is not None:
                return wx
        except Exception as e:
            log.info("open-meteo failed: %s", e)
        try:
            wx = self._nws(lat, lon, t)
            if wx:
                return wx
        except Exception as e:
            log.info("nws failed: %s", e)
        return {"wind_mph": None, "wx_source": None, "wx_error": "no forecast (Open-Meteo and NWS unavailable or out of range)"}

    # -- scan --
    def _events(self, now: datetime) -> list[dict]:
        evs, d0 = {}, now.astimezone(ET).date()
        for k in range(DAYS + 1):
            d = d0 + timedelta(days=k)
            r = self.http.get(ESPN, params={"dates": d.strftime("%Y%m%d")})
            r.raise_for_status()
            for e in r.json().get("events", []):
                evs[e["id"]] = e
        return list(evs.values())

    def _kalshi(self) -> dict:
        byev, cursor = {}, None
        for _ in range(4):
            ms, cursor = self.pub.markets(status="open", series_ticker=SERIES, limit=1000, cursor=cursor)
            for m in ms:
                byev.setdefault(m.get("event_ticker", ""), []).append(m)
            if not cursor:
                break
        return byev

    def scan(self) -> dict:
        t0 = self.now()
        now = datetime.fromtimestamp(t0, timezone.utc)
        events = self._events(now)
        errors = []
        try:
            byev = self._kalshi()
        except Exception as e:   # no Kalshi prices this run: still show the wind
            byev = {}
            errors.append(f"kalshi: {type(e).__name__}")
        rows, wx_t0 = [], time.monotonic()
        for ev in events:
            c = ev["competitions"][0]
            if c["status"]["type"]["state"] != "pre":
                continue
            st = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
            if st < now:
                continue
            t = {x["homeAway"]: x["team"]["abbreviation"] for x in c["competitors"]}
            v = c.get("venue", {})
            name = v.get("fullName", "")
            s = STAD.get(name)
            roof = s[2] if s else ("dome" if v.get("indoor") else "open")
            od = next((o for o in (c.get("odds") or []) if o.get("overUnder")), None)
            dk = _f(od.get("overUnder")) if od else None
            row = {"id": ev["id"], "game": f"{t['away']} @ {t['home']}", "kickoff": st.isoformat(),
                   "kickoff_ct": st.astimezone(CT).strftime("%a %b %d, %-I:%M %p CT"), "venue": name, "roof": roof,
                   "dk_total": dk, "wind_mph": None}
            if roof != "dome" and s:
                if time.monotonic() - wx_t0 < WX_BUDGET_S:
                    row.update(self.weather(s[0], s[1], st))
                else:
                    row["wx_error"] = "weather time budget used up this run"
            elif roof != "dome":
                row["wx_error"] = f"unknown venue {name!r}"
            w = row.get("wind_mph") or 0
            row["flag"] = bool(roof == "open" and w >= WIND)
            codes = kalshi_codes(st, t["away"], t["home"])
            evk = next((e for e in byev if e.split("-", 1)[-1] in codes), None)
            row["kalshi_event"] = evk
            m = pick_strike(byev[evk], dk) if evk else None
            row["under"] = under_quote(m) if m else None
            rows.append(row)
        rows.sort(key=lambda r: (-(r.get("wind_mph") or -1), r["kickoff"]))
        for r in rows:
            if r["flag"] and r["id"] not in self.st["history"]:
                self.st["history"][r["id"]] = {**r, "first_flagged": t0}
        if len(self.st["history"]) > 300:
            keep = sorted(self.st["history"].items(), key=lambda kv: -kv[1].get("first_flagged", 0))[:300]
            self.st["history"] = dict(keep)
        self.st.update(rows=rows, last_scan=t0, scan_errors=errors)
        return {"games": len(rows), "flagged": sum(r["flag"] for r in rows)}

    def run(self, force: bool = False) -> dict:
        due = force or self.now() - float(self.st.get("last_run") or 0) >= EVERY
        if due:
            self.st["last_run"] = self.now()
            try:
                self.scan()
                self.st["last_error"] = None
            except Exception as e:   # ESPN / network trouble: keep the last scan, try again next run
                self.st["last_error"] = f"scan: {type(e).__name__}: {str(e)[:160]}"
            try:
                self.save()
            except OSError as e:
                self.st["last_error"] = f"save: {e}"
        return self.summary()

    def summary(self) -> dict:
        rows = self.st.get("rows") or []
        t0 = self.now()
        live = [r for r in rows if _ts(r.get("kickoff")) > t0]      # drop games that kicked off since the scan
        outdoor = [r for r in live if r["roof"] != "dome"]
        flagged = [r for r in live if r.get("flag")]
        top = max((r for r in outdoor if r["roof"] == "open"), key=lambda r: r.get("wind_mph") or -1, default=None)   # open-air only, like the flag
        return {
            "status": STATUS, "name": "NFL Wind Unders", "series": SERIES, "threshold_mph": WIND,
            "rule": f"Under the Kalshi total nearest the DraftKings line when open-air kickoff wind is {WIND:g}+ mph "
                    "(Open-Meteo forecast, NWS fallback). Retractable roofs and domes are never flagged.",
            "evidence": {"kilcap_n": 267, "kilcap_hit": 0.554, "kilcap_roi": 0.058, "fourth_value_roi": 0.08},
            "flagged": flagged, "games": [r for r in outdoor if not r.get("flag")][:8],
            "max_wind": None if not top or top.get("wind_mph") is None else {"game": top["game"], "wind_mph": top["wind_mph"],
                                                                            "kickoff_ct": top["kickoff_ct"]},
            "n_games": len(live), "n_outdoor": len(outdoor), "days": DAYS,
            "history": sorted(self.st["history"].values(), key=lambda r: -r.get("first_flagged", 0))[:10],
            "last_scan": self.st.get("last_scan"), "last_error": self.st.get("last_error"),
            "scan_errors": self.st.get("scan_errors") or [], "scan_every_s": EVERY,
        }


def _ts(iso) -> float:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def run(public, data_dir: Path, http: httpx.Client | None = None, force: bool = False) -> dict:
    """Publisher entry point. Never raises."""
    try:
        return NflWind(public, data_dir, http).run(force=force)
    except Exception as e:  # pragma: no cover - last-resort guard
        return {"status": STATUS, "name": "NFL Wind Unders", "threshold_mph": WIND, "flagged": [], "games": [],
                "max_wind": None, "last_error": f"{type(e).__name__}: {e}"}
