"""Pod fund: paper book maths, server-side pre-trade checks, stops, and the HTTP guard."""
import pytest
from fastapi.testclient import TestClient

from conftest import FakePublic
from kil_capital.api.app import create_app
from kil_capital.api.terminal import Terminal
from kil_capital.pods.engine import START, SYMS, OrderError, PodFund


OPEN = 1796832000.0     # Wed 2026-12-09 11:00 New York: the stock market is open


class Clock:
    def __init__(self, t=OPEN):
        self.t = t

    def __call__(self):
        return self.t


class FakeSource:
    name = "fake"

    def __init__(self, clock=None):
        self.clock = clock or Clock()
        # 60 business days; every symbol alternates +1% / -1% so history is known exactly
        self.dates = [f"2026-09-{d:02d}" for d in range(1, 31)] + [f"2026-10-{d:02d}" for d in range(1, 31)]
        self.close = {s: [100.0 * (1.01 if i % 2 else 1.0) for i in range(60)] for s in SYMS}
        self.last = {s: 100.0 for s in SYMS}
        self.fail = False

    def fetch(self, syms):
        if self.fail:
            raise RuntimeError("source down")
        return {"dates": self.dates, "close": self.close, "adv": {s: 1e9 for s in syms}, "last": dict(self.last),
                "spy_ts": self.clock()}


@pytest.fixture
def fund(tmp_path):
    clock = Clock()
    f = PodFund(tmp_path / "pods.json", source=FakeSource(clock), refresh_s=0, clock=clock)
    f.refresh()
    return f


def order(**kw):
    return {"pod": "axe", "sym": "AAPL", "side": "Buy", "qty": 1000, "type": "Market", **kw}


def test_starts_flat_at_ten_million(fund):
    s = fund.snapshot()
    assert s["ready"] and s["nav"] == START and s["positions"] == [] and s["expo"]["gross"] == 0


def test_buy_pays_spread_and_marks_to_price(fund):
    r = fund.submit(order())
    assert r["ok"]
    pos = fund.S["pos"]["axe"]["AAPL"]
    assert pos["q"] == 1000 and pos["avg"] > 100.0                      # bought above last: spread + impact
    assert fund.nav() < START                                           # costs come out of NAV at once
    fund.source.last["AAPL"] = 110.0
    fund.refresh()
    assert fund.pod_pnl("axe") == pytest.approx(1000 * (110 - pos["avg"]) - fund.S["st"]["axe"]["fees"])


def test_sell_through_zero_realises_and_opens_short(fund):
    fund.submit(order())
    avg = fund.S["pos"]["axe"]["AAPL"]["avg"]
    fund.source.last["AAPL"] = 105.0
    fund.submit(order(side="Sell", qty=1500))
    pos, f = fund.S["pos"]["axe"]["AAPL"], fund.S["fills"][0]
    assert pos["q"] == -500 and pos["avg"] == f["px"]
    assert fund.S["st"]["axe"]["real"] == pytest.approx(1000 * (f["px"] - avg))


def test_restricted_name_is_blocked_and_logged(fund):
    fund.restrict("AAPL", "conflict")
    r = fund.submit(order())
    assert not r["ok"] and "Restricted list" in r["message"]
    assert "AAPL" not in fund.S["pos"]["axe"]
    assert fund.S["clear"][0]["ok"] is False and fund.S["clear"][0]["fails"] == ["Restricted list"]
    fund.unrestrict("AAPL")
    assert fund.submit(order())["ok"]                                   # the block was the list, nothing else


def test_single_name_and_gross_limits_block(fund):
    r = fund.submit(order(qty=8000))                                    # $800k > 35% of $2M
    assert not r["ok"] and "Single-name limit" in r["message"]
    assert fund.submit(order(qty=6000))["ok"]                           # $600k is inside it


def test_stops_halve_limits_then_lock_to_reducing_orders(fund):
    fund.submit(order(qty=7000))                                        # $700k long in a $2M pod
    fund.source.last["AAPL"] = 85.0                                     # -$105k = -5.25%
    fund.refresh()
    assert fund.status("axe") == "reduced"
    r = fund.submit(order(sym="MSFT", qty=5000))                        # $500k > halved 17.5% name limit ($350k)
    assert not r["ok"] and "Single-name limit" in r["message"]
    fund.source.last["AAPL"] = 70.0                                     # -$210k = -10.5%
    fund.refresh()
    assert fund.status("axe") == "locked"
    assert not fund.submit(order(sym="MSFT", qty=10))["ok"]             # new risk refused
    assert fund.submit(order(side="Sell", qty=1000))["ok"]              # cutting the loser is allowed
    assert any("−10% stop" in x["x"] for x in fund.S["log"])
    fund.reinstate("axe")
    assert fund.status("axe") == "ok" and fund.submit(order(sym="MSFT", qty=10))["ok"]


def test_var_replays_real_history(fund):
    # alternating +1% / -1.0%: a $100k long loses ~$990 on its worst days
    v = fund.hvar({"AAPL": 100_000.0})
    assert v["v99"] == pytest.approx(100_000 * (1 - 1 / 1.01), rel=1e-6)
    assert fund.hvar({"AAPL": 100_000.0, "MSFT": -100_000.0})["v99"] == pytest.approx(0, abs=1e-6)   # perfect hedge


def test_limit_order_rests_then_fills_at_limit(fund):
    assert fund.submit(order(type="Limit", limit=98.0))["ok"]
    assert "AAPL" not in fund.S["pos"]["axe"] and len(fund.S["orders"]) == 1
    fund.source.last["AAPL"] = 97.5
    fund.refresh()
    assert fund.S["pos"]["axe"]["AAPL"] == {"q": 1000.0, "avg": 98.0} and fund.S["orders"] == []


def test_closed_market_queues_stock_orders_until_the_open(fund):
    fund.clock.t = OPEN + 7 * 3600                                      # 18:00 New York
    r = fund.submit(order())
    assert r["ok"] and "queued" in r["message"] and "AAPL" not in fund.S["pos"]["axe"]
    assert fund.submit(order(sym="BTC", qty=1))["ok"] and fund.S["pos"]["axe"]["BTC"]["q"] == 1     # crypto trades all hours
    fund.refresh()
    assert "AAPL" not in fund.S["pos"]["axe"]                           # still shut: still waiting
    fund.clock.t = OPEN + 24 * 3600                                     # next morning
    fund.source.last["AAPL"] = 103.0                                    # it gapped overnight
    fund.refresh()
    assert fund.S["pos"]["axe"]["AAPL"]["avg"] > 103.0 and fund.S["orders"] == []     # filled at the open's price, not last night's


def test_holiday_reads_as_closed(fund):
    fund.source.clock = Clock(OPEN - 3 * 86400)                         # SPY has not printed for days
    fund.refresh()
    assert not fund.market_open() and "queued" in fund.submit(order())["message"]


def test_carry_is_charged_at_the_day_roll(fund):
    fund.submit(order(side="Sell", qty=5000))                           # $500k short
    fees = fund.S["st"]["axe"]["fees"]
    fund.clock.t = OPEN + 24 * 3600
    fund.refresh()
    assert fund.S["st"]["axe"]["fees"] - fees == pytest.approx(500_000 * 0.005 / 252, rel=1e-3)


def test_beta_is_fitted_from_history(fund):
    assert fund.beta("AAPL") == pytest.approx(1.0)                      # every fake symbol moves exactly with SPY
    fund.source.close["TLT"] = [100.0 * (1.0 if i % 2 else 1.01) for i in range(60)]     # moves exactly against it
    fund.refresh()
    assert fund.beta("TLT") == pytest.approx(-1.0, rel=1e-2)


def test_stop_alert_and_daily_report(fund, tmp_path):
    fund.add_idea({"sym": "AAPL", "dir": "Long", "pod": "axe", "title": "t", "target": 120, "stop": 95, "conv": 3})
    fund.idea_action(fund.S["ideas"][0]["id"], "live")
    fund.submit(order())
    fund.source.last["AAPL"] = 94.0
    fund.refresh()
    assert any("through its stop" in a[1] for a in fund.snapshot()["alerts"])
    md = fund.report()
    assert "## Pods" in md and "Principal book" in md and "through its stop" in md and "Buy 1000 AAPL" in md
    fund.clock.t = OPEN + 5.5 * 3600                                    # 16:30: the close has passed
    fund.refresh()
    assert (tmp_path / "pod_reports" / "2026-12-09.md").read_text().startswith("# Kil Capital pod fund: 2026-12-09")


def test_pitch_keeps_its_own_result_and_scorecard(fund):
    fund.add_idea({"sym": "AAPL", "dir": "Long", "pod": "axe", "title": "t", "target": 120, "stop": 95, "conv": 4})
    iid = fund.S["ideas"][0]["id"]
    fund.submit(order(idea=iid))
    fund.submit(order(sym="MSFT", idea=iid))                            # wrong symbol for this pitch: not attributed
    fund.source.last["AAPL"] = 110.0
    fund.submit(order(side="Sell", idea=iid))
    idea = fund.snapshot()["ideas"][0]
    assert idea["held"] == 0 and 9_900 < idea["pnl"] < 10_000           # ~$10 a share on 1,000, less costs
    with pytest.raises(OrderError):
        fund.idea_action(iid, "close")                                  # a traded pitch cannot close without a lesson
    fund.idea_action(iid, "close", "sold too early")
    assert fund.S["ideas"][0]["lesson"] == "sold too early"
    sc = fund.scorecard()
    assert sc["all"] == {"n": 1, "wins": 1, "pnl": pytest.approx(idea["pnl"]), "avg": pytest.approx(idea["pnl"])}
    assert sc["by_conv"][4]["n"] == 1 and sc["by_conv"][3]["n"] == 0


def test_monthly_returns_compound(fund):
    fund.submit(order(qty=5000))
    for day, px in ((1, 102.0), (2, 101.0)):
        fund.clock.t = OPEN + day * 86400
        fund.source.last["AAPL"] = px
        fund.refresh()
    m = fund.months()
    assert [x["m"] for x in m] == ["2026-12"] and m[0]["ret"] == pytest.approx(fund.nav() / fund.S["recs"][0]["nav"] - 1, rel=1e-9)


def test_record_is_sealed_and_tampering_is_caught(fund):
    fund.submit(order(qty=5000))
    for day, px in ((1, 102.0), (2, 101.0), (5, 103.0)):
        fund.clock.t = OPEN + day * 86400
        fund.source.last["AAPL"] = px
        fund.refresh()
    r = fund.record_check()
    assert r["ok"] and r["sealed"] == 3 and len(r["head"]) == 64
    fund.S["recs"][1]["nav"] += 50_000                                  # someone improves an old day
    bad = fund.record_check()
    assert not bad["ok"] and bad["bad"] == fund.S["recs"][1]["d"]


def test_correlated_positions_are_flagged_as_one_bet(fund):
    fund.source.close["TLT"] = [100.0 * (1.0 if i % 2 else 1.01) for i in range(60)]     # moves exactly against the rest
    fund.refresh()
    fund.submit(order())                                                # long AAPL
    fund.submit(order(sym="MSFT"))                                      # long MSFT: same moves, same direction
    fund.submit(order(sym="TLT", pod="macro"))                          # long TLT: opposite moves, a hedge
    c = fund.correlations()
    pairs = {(a, b) for a, b, _ in c["flags"]}
    assert pairs == {("AAPL", "MSFT")}
    fund.submit(order(sym="TLT", pod="macro", side="Sell", qty=2000))   # now short TLT: it falls when the others fall
    assert len(fund.correlations()["flags"]) == 3


def test_capital_cannot_exceed_the_fund(fund):
    with pytest.raises(OrderError):
        fund.set_capital("axe", 9_000_000)
    fund.set_capital("axe", 2_500_000)
    assert fund.S["st"]["axe"]["cap"] == 2_500_000


def test_bad_orders_are_refused(fund):
    for bad in (order(sym="ZZZZ"), order(qty=0), order(qty=-5), order(side="Hold"), order(pod="nope"), order(type="Limit", limit=0)):
        with pytest.raises(OrderError):
            fund.submit(bad)


def test_state_survives_restart_and_source_outage(fund, tmp_path):
    fund.submit(order())
    again = PodFund(tmp_path / "pods.json", source=fund.source, refresh_s=0, clock=fund.clock)
    again.refresh()
    assert again.S["pos"]["axe"]["AAPL"]["q"] == 1000
    again.source.fail = True
    again.refresh(force=True)
    assert again.error and again.snapshot()["ready"]                    # keeps the last good prices and says so


def test_no_prices_means_not_ready(tmp_path):
    src = FakeSource()
    src.fail = True
    f = PodFund(tmp_path / "p.json", source=src, refresh_s=0)
    assert f.snapshot()["ready"] is False


@pytest.fixture
def client(settings, tmp_path):
    T = Terminal(settings, public=FakePublic([]), start_loops=False)
    clock = Clock()
    pods = PodFund(tmp_path / "pods.json", source=FakeSource(clock), refresh_s=0, clock=clock, linked=T.paper_summary)
    return TestClient(create_app(T, token="tok", port=8000, pods=pods), base_url="http://127.0.0.1:8000"), T


def test_api_guard_and_trade(client):
    c, T = client
    body = order()
    assert c.post("/api/pods/trade", json=body).status_code == 403                          # no token
    assert c.post("/api/pods/trade", json=body, headers={"X-Kil-Token": "tok", "origin": "http://evil.com"}).status_code == 403
    r = c.post("/api/pods/trade", json=body, headers={"X-Kil-Token": "tok"})
    assert r.status_code == 200 and r.json()["ok"]
    s = c.get("/api/pods").json()
    assert s["positions"][0]["sym"] == "AAPL" and any(p["linked"] for p in s["pods"])       # Kalshi paper book shows as a pod
    assert c.post("/api/pods/trade", json=order(sym="ZZZZ"), headers={"X-Kil-Token": "tok"}).status_code == 400
    assert any(r["action"] == "pods.trade" for r in T.ledger.audit_rows(20))                # audited
    assert "tok" in c.get("/pods").text


def test_pod_fund_adds_no_broker(client):
    """Paper only: the pod fund must not bring in a venue, a key or a brokerage client."""
    c, T = client
    import inspect
    from kil_capital.pods import engine, routes
    src = inspect.getsource(engine) + inspect.getsource(routes)
    assert T.venue is None and c.get("/api/status").json()["mode"] == "RECOMMEND-ONLY"
    for word in ("api_key", "secret", "alpaca", "authorization", "os.environ"):
        assert word not in src.lower(), word


# ---- strategies: tested rules that run a pod on their own ------------------------------------
PASSED = {"strategies": {"trend": {"passed": True}, "momentum": {"passed": False}}}


class TrendSource(FakeSource):
    """260 days: SPY and GLD rise every day (above their 200-day average), everything else is flat."""
    def __init__(self, clock=None):
        super().__init__(clock)
        from datetime import date, timedelta
        self.dates = [(date(2026, 12, 8) - timedelta(days=259 - i)).isoformat() for i in range(260)]
        self.close = {s: [100.0 + (i * (.1 + .02 * (i % 2)) if s in ("SPY", "GLD") else -.5 * (i % 2)) for i in range(260)] for s in SYMS}
        self.last = {s: self.close[s][-1] for s in SYMS}


@pytest.fixture
def auto(tmp_path):
    clock = Clock()
    f = PodFund(tmp_path / "pods.json", source=TrendSource(clock), refresh_s=0, clock=clock, backtests=PASSED)
    f.refresh()
    return f


def test_strategies_are_off_until_switched_on(auto):
    auto.refresh(force=True)
    assert auto.S["fills"] == [] and not any(x["on"] for x in auto.snapshot()["strategies"]["list"])


def test_a_strategy_that_failed_its_backtest_cannot_be_switched_on(auto):
    with pytest.raises(OrderError):
        auto.set_strategy("momentum", True)
    assert not auto.S["auto"].get("momentum", {}).get("on")


def test_passing_strategy_trades_the_pod_to_its_targets_once_per_period(auto):
    auto.set_strategy("trend", True)
    pos = auto.S["pos"]["macro"]
    assert set(pos) == {"SPY", "GLD"}                               # only the two markets in an uptrend are held
    cap = auto.S["st"]["macro"]["cap"]
    for s in pos:
        assert pos[s]["q"] * auto.px[s] == pytest.approx(.30 * cap, rel=.02)    # capped at 30% each, the rest is cash
    assert all(c["ok"] for c in auto.S["clear"]) and all(f["note"].startswith("auto:") for f in auto.S["fills"])
    n = len(auto.S["fills"])
    auto.refresh(force=True)
    assert len(auto.S["fills"]) == n                                # same week: no second rebalance
    auto.source.last["GLD"] = 50.0                                  # gold falls below its average; next week it is sold
    auto.clock.t += 7 * 86400
    auto.refresh(force=True)
    assert "GLD" not in auto.S["pos"]["macro"] and "SPY" in auto.S["pos"]["macro"]
    assert auto.snapshot()["gates"][4][1]                           # strategy positions count as having a written rule


def test_strategy_orders_obey_the_restricted_list_and_wait_for_the_open(auto):
    auto.restrict("SPY", "test")
    auto.clock.t += 12 * 3600                                       # 11pm: market shut, nothing trades
    auto.set_strategy("trend", True)
    assert auto.S["fills"] == []
    auto.clock.t += 12 * 3600
    auto.refresh(force=True)
    assert set(auto.S["pos"]["macro"]) == {"GLD"} and any(not c["ok"] and c["sym"] == "SPY" for c in auto.S["clear"])


def test_strategy_switch_over_http(client):
    c, _ = client
    assert c.post("/api/pods/strategy", json={"id": "trend", "on": True}).status_code == 403
    r = c.post("/api/pods/strategy", json={"id": "momentum", "on": True}, headers={"X-Kil-Token": "tok"})
    assert r.status_code == 400 and "did not pass" in r.json()["detail"]


# ---- stricter backtest, live tracking, capital rule, cloud runner -----------------------------
def test_backtest_trades_a_day_late_and_charges_shorts():
    from kil_capital.pods.strategies import simulate
    dates = [f"2020-01-{d:02d}" for d in range(1, 12)]
    close = {"A": [100.0, 100, 100, 200, 200, 200, 200, 200, 200, 200, 200]}
    st = {"period": "monthly", "universe": ["A"], "fn": lambda h: {"A": 1.0}}
    curve = simulate(st, dates, close, {"A": "EQ"}, start="2020-01-03")
    assert curve[-1][1] < 1.0 and curve[-1][1] == pytest.approx(1 - 5 / 1e4)      # decided on the 3rd, bought on the 4th AFTER the jump
    short = simulate({**st, "fn": lambda h: {"A": -1.0}}, dates, close, {"A": "EQ"}, start="2020-01-03")
    assert short[-1][1] < curve[-1][1]                                              # the short also pays borrow every day


def test_live_tracking_compares_the_pod_with_the_tested_rule(auto):
    auto.set_strategy("trend", True)
    t = next(x for x in auto.snapshot()["strategies"]["list"] if x["id"] == "trend")["track"]
    assert t == {"days": 1, "ready": False} or (t and not t["ready"])               # not enough days yet, and it says so


def test_capital_rule_waits_for_a_record_then_moves_capital_to_what_worked(fund):
    assert not fund.allocation()["ready"]
    with pytest.raises(OrderError):
        fund.apply_allocation()
    R = fund.S["recs"]
    for i in range(1, 25):                                                          # 24 days: axe earns steadily, lse loses steadily
        R.append({"d": f"2026-11-{i:02d}", "nav": START, "pnl": 0.0, "beta": 0.0, "beta0": 0.0, "spy0": 100.0,
                  "pods": {"axe": 1000.0 * i + (50 if i % 2 else 0), "lse": -1000.0 * i - (50 if i % 2 else 0)}})
    rows = {r["pod"]: r for r in fund.allocation()["rows"]}
    assert rows["axe"]["target"] == 3.0e6 and rows["lse"]["target"] == 1.0e6        # 1.5x and 0.5x of the 2.0M start
    assert rows["macro"]["target"] == rows["macro"]["cap"]                          # a pod that never traded is left alone
    fund.apply_allocation()
    assert fund.S["st"]["axe"]["cap"] == 3.0e6 and sum(x["cap"] for x in fund.S["st"].values()) <= START


def test_cloud_run_switches_on_only_passed_rules_and_reports_new_alerts_once(auto, tmp_path):
    from kil_capital.pods.daily import run
    auto.restrict("SPY", "test")
    new = run(tmp_path / "book", fund=auto, config={"strategies": ["trend", "momentum"]})
    assert auto.S["auto"]["trend"]["on"] and not auto.S["auto"].get("momentum", {}).get("on")
    assert any("blocked" in x and "SPY" in x for x in new) and (tmp_path / "book" / "alerts.md").exists()
    assert (tmp_path / "book" / "latest.md").read_text().startswith("# Kil Capital pod fund")
    assert run(tmp_path / "book", fund=auto, config={"strategies": ["trend"]}) == []    # same alert is not sent twice
    assert not (tmp_path / "book" / "alerts.md").exists()
