"""Pod fund: paper book maths, server-side pre-trade checks, stops, and the HTTP guard."""
import pytest
from fastapi.testclient import TestClient

from conftest import FakePublic
from kil_capital.api.app import create_app
from kil_capital.api.terminal import Terminal
from kil_capital.pods.engine import START, SYMS, OrderError, PodFund


class FakeSource:
    name = "fake"

    def __init__(self):
        # 60 business days; every symbol alternates +1% / -1% so history is known exactly
        self.dates = [f"2026-09-{d:02d}" for d in range(1, 31)] + [f"2026-10-{d:02d}" for d in range(1, 31)]
        self.close = {s: [100.0 * (1.01 if i % 2 else 1.0) for i in range(60)] for s in SYMS}
        self.last = {s: 100.0 for s in SYMS}
        self.fail = False

    def fetch(self, syms):
        if self.fail:
            raise RuntimeError("source down")
        return {"dates": self.dates, "close": self.close, "adv": {s: 1e9 for s in syms}, "last": dict(self.last)}


@pytest.fixture
def fund(tmp_path):
    f = PodFund(tmp_path / "pods.json", source=FakeSource(), refresh_s=0, clock=lambda: 1796850000.0)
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
    pods = PodFund(tmp_path / "pods.json", source=FakeSource(), refresh_s=0, linked=T.paper_summary)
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
