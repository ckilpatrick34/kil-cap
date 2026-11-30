"""CBB alt-spread PAPER tracker and NFL wind-under SCANNER: no network, no keys, no orders."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from kil_capital import publish
from kil_capital.research import cbb_alt_paper as C
from kil_capital.research import nfl_wind as N

T0 = datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc).timestamp()   # Mon 10:00 AM CT


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- CBB alt-spread paper tracker
def cbb_sb(start_iso, spread=-10.5):
    return {"events": [{"id": "401", "date": start_iso, "competitions": [{
        "status": {"type": {"state": "pre"}},
        "odds": [{"spread": spread, "provider": {"name": "DraftKings"}}],
        "competitors": [
            {"homeAway": "home", "team": {"location": "UConn", "shortDisplayName": "UConn", "displayName": "UConn Huskies",
                                          "name": "Huskies", "abbreviation": "CONN"}},
            {"homeAway": "away", "team": {"location": "Rider", "shortDisplayName": "Rider", "displayName": "Rider Broncs",
                                          "name": "Broncs", "abbreviation": "RID"}}]}]}]}


def cbb_mk(strike, bid, ask, bid_sz=100, ask_sz=100):
    t = f"KXNCAAMBSPREAD-26NOV30RIDCONN-CONN{int(strike + 0.5)}"
    return {"ticker": t, "event_ticker": "KXNCAAMBSPREAD-26NOV30RIDCONN", "floor_strike": strike,
            "yes_sub_title": f"UConn wins by over {strike} Points", "title": f"UConn wins by over {strike}?",
            "rules_primary": f"If UConn wins by more than {strike} points in the Rider vs UConn men's college basketball "
                             "game originally scheduled for Nov 30, 2026, then the market resolves to Yes.",
            "yes_bid_dollars": f"{bid:.2f}", "yes_ask_dollars": f"{ask:.2f}",
            "yes_bid_size_fp": str(bid_sz), "yes_ask_size_fp": str(ask_sz)}


class CbbPub:
    def __init__(self, markets):
        self.ms, self.results, self.fail = markets, {}, False

    def markets(self, **kw):
        if self.fail:
            raise httpx.HTTPStatusError("429 too many requests", request=None, response=None)
        assert kw["series_ticker"] == C.SERIES
        return list(self.ms), None

    def market(self, t):
        return {"ticker": t, "status": "finalized", "result": self.results.get(t, "")}

    def get(self, *a, **k):
        raise AssertionError("listing sizes are present, the order book must not be read")


def cbb_http(sb, calls):
    def h(req):
        calls.append(str(req.url))
        return httpx.Response(200, json=sb)
    return httpx.Client(transport=httpx.MockTransport(h))


@pytest.fixture
def no_seed(monkeypatch, tmp_path):
    monkeypatch.setattr(C, "SEED", tmp_path / "missing.json")


def market_set():
    return [cbb_mk(4.5, 0.58, 0.60),                 # fair ~72% YES at 60c: HIGH-PRIORITY signal (6 pts from line)
            cbb_mk(10.5, 0.48, 0.52),                # at the line: no value
            cbb_mk(20.5, 0.30, 0.32),                # NO at 70c vs fair ~83%: FAR signal
            cbb_mk(24.5, 0.20, 0.22, bid_sz=2)]      # value but only $1.60 resting: no signal


def test_fair_model_matches_frozen_logger():
    # the box logger priced UConn -44.5 vs strike 60.5 at 93.15% for NO
    assert 1 - C.fair_cover(44.5, 60.5) == pytest.approx(0.9315, abs=5e-4)
    assert C.fair_cover(3.0, 3.0) == pytest.approx(0.5)
    assert C.fee(0.60, 16) == 0.27 and C.contracts(0.60) == 16


def test_cbb_scan_flags_edge_depth_and_priority(tmp_path, no_seed):
    start = datetime.fromtimestamp(T0 + 3 * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    calls, pub = [], CbbPub(market_set())
    tr = C.CbbAltPaper(pub, tmp_path, cbb_http(cbb_sb(start), calls), now=Clock(T0))
    s = tr.run()
    keys = {r["ticker"].rsplit("-", 1)[1] + "|" + r["bet"]: r for r in s["active"]}
    assert set(keys) == {"CONN5|yes", "CONN21|no"}
    assert keys["CONN5|yes"]["priority"] == "HIGH-PRIORITY" and keys["CONN5|yes"]["dist_from_line"] == 6.0
    assert keys["CONN21|no"]["priority"] == "FAR" and keys["CONN21|no"]["price"] == 0.70
    assert all(r["edge_after_fee"] >= 0.05 and r["depth_usd"] >= 10 for r in s["active"])
    assert s["active"][0]["priority"] == "HIGH-PRIORITY"            # within-6 signals listed first
    assert s["status"] == "PAPER" and s["n_signals"] == 2 and s["n_graded"] == 0
    assert s["pass_bar"] == {"need": 200, "n": 0, "progress": 0.0, "roi_ok": False, "clv_ok": False, "passed": False}
    assert json.loads((tmp_path / C.FILE).read_text())["signals"]       # ledger persisted in the data dir


def test_cbb_throttle_clv_and_grading(tmp_path, no_seed):
    start_ts = T0 + 3 * 3600
    start = datetime.fromtimestamp(start_ts, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    calls, pub, clock = [], CbbPub(market_set()), Clock(T0)
    http = cbb_http(cbb_sb(start), calls)
    C.CbbAltPaper(pub, tmp_path, http, now=clock).run()
    n = len(calls)
    clock.t += 60
    C.CbbAltPaper(pub, tmp_path, http, now=clock).run()
    assert len(calls) == n                                            # throttled: no new ESPN calls
    # 40 min later, before tip: the HIGH-PRIORITY strike moved our way -> CLV is recorded, no duplicate bet
    clock.t = T0 + 2400
    pub.ms = [cbb_mk(4.5, 0.66, 0.68)] + market_set()[1:]
    s = C.CbbAltPaper(pub, tmp_path, http, now=clock).run()
    assert s["n_signals"] == 2
    # after the game: UConn won by 25 -> YES 4.5 wins, NO 20.5 loses
    clock.t = start_ts + 3 * 3600
    pub.results = {"KXNCAAMBSPREAD-26NOV30RIDCONN-CONN5": "yes", "KXNCAAMBSPREAD-26NOV30RIDCONN-CONN21": "yes"}
    s = C.CbbAltPaper(pub, tmp_path, http, now=clock).run()
    assert s["n_graded"] == 2 and s["wins"] == 1 and s["win_rate"] == 0.5
    rec = {r["ticker"].rsplit("-", 1)[1]: r for r in s["recent"]}
    assert rec["CONN5"]["pnl"] == pytest.approx(16 * 0.40 - 0.27)
    assert rec["CONN5"]["clv"] == pytest.approx(0.07)
    assert rec["CONN21"]["pnl"] == pytest.approx(-14 * 0.70 - C.fee(0.70, 14))
    assert s["by_priority"]["HIGH-PRIORITY"]["n"] == 1 and s["by_priority"]["HIGH-PRIORITY"]["wins"] == 1
    assert s["roi"] == pytest.approx(s["pnl"] / s["cost"], abs=1e-3)
    assert s["pass_bar"]["n"] == 2 and s["pass_bar"]["progress"] == 0.01 and not s["pass_bar"]["passed"]
    assert s["active"] == []                                          # game is over


def test_cbb_rate_limit_keeps_ledger_and_never_raises(tmp_path, no_seed):
    start = datetime.fromtimestamp(T0 + 3 * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    pub, clock = CbbPub(market_set()), Clock(T0)
    C.CbbAltPaper(pub, tmp_path, cbb_http(cbb_sb(start), []), now=clock).run()
    pub.fail, clock.t = True, T0 + 3600
    s = C.CbbAltPaper(pub, tmp_path, cbb_http(cbb_sb(start), []), now=clock).run()
    assert "scan" in s["last_error"] and s["n_signals"] == 2


def test_cbb_espn_outage_never_raises(tmp_path, no_seed):
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    s = C.CbbAltPaper(CbbPub([]), tmp_path, http, now=Clock(T0)).run()
    assert s["last_error"].startswith("scan") and s["n_graded"] == 0


def test_cbb_seed_carries_the_first_forward_signal(tmp_path):
    s = C.CbbAltPaper(CbbPub([]), tmp_path, cbb_http({"events": []}, []), now=Clock(T0)).summary()
    assert s["n_signals"] >= 1 and s["active"][0]["ticker"] == "KXNCAAMBSPREAD-26NOV30RIDCONN-CONN61"


# ---------------------------------------------------------------- NFL wind-under scanner
KICK = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)   # Sun Dec 6 12:00 PM CT


def nfl_ev(eid, away, home, venue, total=44.5, indoor=False):
    return {"id": eid, "date": KICK.strftime("%Y-%m-%dT%H:%MZ"), "competitions": [{
        "status": {"type": {"state": "pre"}}, "venue": {"fullName": venue, "indoor": indoor},
        "odds": [{"overUnder": total}],
        "competitors": [{"homeAway": "home", "team": {"abbreviation": home}},
                        {"homeAway": "away", "team": {"abbreviation": away}}]}]}


def nfl_http(winds, om_status=200, calls=None):
    """winds: {rounded latitude: mph}. ESPN returns the games only on Dec 6."""
    times = [(KICK + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00") for h in range(-48, 48)]

    def h(req):
        u = str(req.url)
        if calls is not None:
            calls.append(u)
        if "espn" in u:
            evs = [nfl_ev("1", "KC", "BUF", "Highmark Stadium"), nfl_ev("2", "NYJ", "CHI", "Soldier Field", 38.5),
                   nfl_ev("3", "DEN", "LV", "Allegiant Stadium"), nfl_ev("4", "DAL", "HOU", "NRG Stadium")]
            return httpx.Response(200, json={"events": evs if req.url.params["dates"] == "20261206" else []})
        if "open-meteo" in u:
            if om_status != 200:
                return httpx.Response(om_status)
            w = winds[round(float(req.url.params["latitude"]))]
            n = len(times)
            return httpx.Response(200, json={"hourly": {"time": times, "wind_speed_10m": [w] * n, "wind_gusts_10m": [w + 8] * n,
                                                        "temperature_2m": [31] * n, "precipitation_probability": [10] * n}})
        if "weather.gov/points" in u:
            return httpx.Response(200, json={"properties": {"forecastHourly": "https://api.weather.gov/hourly/x"}})
        if "weather.gov/hourly" in u:
            return httpx.Response(200, json={"properties": {"periods": [
                {"startTime": KICK.isoformat(), "windSpeed": "15 to 21 mph", "temperature": 30,
                 "probabilityOfPrecipitation": {"value": 20}}]}})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(h))


class NflPub:
    def markets(self, **kw):
        assert kw["series_ticker"] == N.SERIES
        ev = "KXNFLTOTAL-26DEC06KCBUF"
        return [{"ticker": f"{ev}-{s}", "event_ticker": ev, "floor_strike": s - 0.5, "yes_bid_dollars": b, "yes_ask_dollars": a,
                 "yes_bid_size_fp": "200", "yes_ask_size_fp": "150"}
                for s, b, a in ((42, "0.60", "0.62"), (45, "0.45", "0.47"), (48, "0.30", "0.33"))], None


def test_nfl_flags_15mph_open_air_with_kalshi_under(tmp_path):
    s = N.NflWind(NflPub(), tmp_path, nfl_http({43: 18.4, 42: 9.0, 30: 25.0}), now=Clock(T0)).run()
    assert s["status"] == "SCANNER" and s["threshold_mph"] == 15
    assert [r["game"] for r in s["flagged"]] == ["KC @ BUF"]
    f = s["flagged"][0]
    assert f["wind_mph"] == 18.4 and f["kickoff_ct"] == "Sun Dec 06, 12:00 PM CT" and f["wx_source"] == "Open-Meteo"
    u = f["under"]
    assert u["strike"] == 44.5 and u["under_ask"] == 0.55 and u["under_bid"] == 0.53
    assert u["depth_contracts"] == 200 and u["depth_usd"] == 110.0
    assert u["taker_breakeven"] == pytest.approx(0.55 + N.fee(0.55, 18) / 18, abs=1e-4)
    # the retractable roof (HOU, 25 mph) is listed but never flagged; the dome is not listed
    assert {r["game"] for r in s["games"]} == {"DAL @ HOU", "NYJ @ CHI"}
    assert s["max_wind"]["game"] == "KC @ BUF" and s["n_games"] == 4 and s["n_outdoor"] == 3
    assert s["history"][0]["game"] == "KC @ BUF"


def test_nfl_no_flags_still_reports_highest_wind(tmp_path):
    s = N.NflWind(NflPub(), tmp_path, nfl_http({43: 11.0, 42: 13.2, 30: 6.0}), now=Clock(T0)).run()
    assert s["flagged"] == [] and s["max_wind"] == {"game": "NYJ @ CHI", "wind_mph": 13.2, "kickoff_ct": "Sun Dec 06, 12:00 PM CT"}
    assert s["games"][0]["game"] == "NYJ @ CHI"


def test_nfl_falls_back_to_nws(tmp_path):
    s = N.NflWind(NflPub(), tmp_path, nfl_http({}, om_status=500), now=Clock(T0)).run()
    assert s["flagged"] and s["flagged"][0]["wx_source"] == "NWS" and s["flagged"][0]["wind_mph"] == 21.0


def test_nfl_errors_and_throttle_never_raise(tmp_path):
    calls = []

    class Down:
        def markets(self, **kw):
            raise RuntimeError("429")
    clock = Clock(T0)
    s = N.NflWind(Down(), tmp_path, nfl_http({43: 18.0, 42: 9.0, 30: 6.0}, calls=calls), now=clock).run()
    assert s["flagged"][0]["under"] is None and s["scan_errors"] == ["kalshi: RuntimeError"]
    n = len(calls)
    clock.t += 120
    N.NflWind(Down(), tmp_path, nfl_http({}, calls=calls), now=clock).run()
    assert len(calls) == n                                             # hourly throttle
    dead = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    s = N.NflWind(Down(), tmp_path / "x", dead, now=clock).run()
    assert s["last_error"].startswith("scan") and s["flagged"] == []


def test_nfl_kalshi_codes_aliases():
    assert "26DEC06JACLA" in N.kalshi_codes(KICK, "JAX", "LAR") or "26DEC06JAXLA" in N.kalshi_codes(KICK, "JAX", "LAR")
    assert "26DEC06WASDAL" in N.kalshi_codes(KICK, "WSH", "DAL")


# ---------------------------------------------------------------- site payload
def test_publish_payload_has_research_block(monkeypatch, tmp_path):
    from tests.test_publish_edge_cap import FakeCrypto, FakeSlate, FakeUfc
    monkeypatch.setattr(publish, "Slate", FakeSlate)
    monkeypatch.setattr(publish, "CryptoDesk", FakeCrypto)
    monkeypatch.setattr(publish, "UfcDesk", FakeUfc)
    monkeypatch.setattr(publish, "_learn_if_due", lambda *a: None)
    monkeypatch.setattr(C, "SEED", tmp_path / "missing.json")
    start = datetime.fromtimestamp(T0 + 3 * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    monkeypatch.setattr(C, "run", lambda pub, d, **k: C.CbbAltPaper(CbbPub(market_set()), d, cbb_http(cbb_sb(start), []),
                                                                      now=Clock(T0)).run())
    monkeypatch.setattr(N, "run", lambda pub, d, **k: N.NflWind(NflPub(), d, nfl_http({43: 18.0, 42: 9.0, 30: 6.0}),
                                                                  now=Clock(T0)).run())
    st = json.loads(publish.dump(publish.build(None, tmp_path)))
    R = st["research"]
    assert R["cbb_alt"]["status"] == "PAPER" and R["nfl_wind"]["status"] == "SCANNER"
    for k in ("pass_bar", "active", "recent", "n_graded", "win_rate", "roi", "avg_clv", "by_priority", "last_scan"):
        assert k in R["cbb_alt"]
    for k in ("flagged", "games", "max_wind", "threshold_mph", "last_scan"):
        assert k in R["nfl_wind"]
    assert st["mode"] == "RECOMMEND-ONLY"
