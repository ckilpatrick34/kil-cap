"""15-minute commodity/FX paper strategy: fee, volatility, pricing, pick filter, stall guard, sizing, runner, grader."""
import math
import random

import pytest

from kil_capital.gauss15m.core import (Calibration, Caps, Rules, StallGuard, VolEngine, kelly_contracts, market_closed,
                                        model_prob, pick, session, taker_fee)
from kil_capital.gauss15m.grade import report, stats
from kil_capital.gauss15m.paper import Runner

T0 = 1797516000.0        # Thu 2026-12-17 14:00 UTC (9am New York): markets open


def test_fee_is_seven_percent_of_p_times_one_minus_p_rounded_up():
    assert taker_fee(1, .50) == .02 and taker_fee(10, .50) == .18 and taker_fee(5, .60) == .09 and taker_fee(1, .99) == .01


def test_vol_engine_recovers_a_known_volatility_and_refuses_without_history():
    v, rng, p, per_sec = VolEngine(), random.Random(3), 100.0, 2e-4
    assert v.sigma(T0) is None
    for i in range(3 * 3600):
        p *= math.exp(rng.gauss(0, per_sec))
        v.add(T0 + i, p)
        if i == 300:
            assert v.sigma(T0 + i) is None                         # five minutes is not enough live history
    assert v.sigma(T0 + 3 * 3600) == pytest.approx(per_sec, rel=.2)


def test_model_probability_and_basis():
    assert model_prob(100, 100, 600, 1e-4) == pytest.approx(.5)
    up = model_prob(100.2, 100, 600, 1e-4)
    assert .5 < up < 1 and model_prob(99.8, 100, 600, 1e-4) == pytest.approx(1 - up, abs=2e-3)
    assert model_prob(100, 100, 600, 1e-4, basis=.2) == pytest.approx(up)          # the basis moves the feed onto the settlement price
    far = model_prob(101, 100, 600, 1e-4)
    assert model_prob(101, 100, 600, 1e-4, df=4) < far                              # fat tails: less sure of a far-away strike
    assert model_prob(101, 100, 0, 1e-4) == 1.0 and model_prob(99, 100, 0, 1e-4) == 0.0


def test_pick_takes_only_mid_band_tight_spread_enough_edge_inside_the_window():
    sig = 1e-4                                                     # model says ~0.79 for spot 100.2 vs strike 100 with 10 minutes left
    t, why = pick(.60, .62, 100.2, 100, 600, sig)
    assert t["side"] == "yes" and t["ask"] == .62 and t["edge"] == pytest.approx(t["prob"] - .62 - .02)
    assert pick(.60, .62, 100.2, 100, 200, sig) == (None, "outside the entry window")
    assert pick(.60, .62, 100.2, 100, 880, sig)[0] is None
    assert pick(.56, .62, 100.2, 100, 600, sig) == (None, "spread too wide")
    assert pick(.74, .76, 100.2, 100, 600, sig)[0] is None          # edge under 3 cents after the fee
    assert pick(.60, .62, 100.2, 100, 600, None)[1] == "no live volatility yet"
    assert pick(.86, .88, 100.6, 100, 600, sig)[0] is None          # favourite above the band: never chased, whatever the edge
    t, _ = pick(.38, .40, 99.8, 100, 600, sig)                      # model says YES ~0.21, so NO at 0.62 is the trade
    assert t["side"] == "no" and t["ask"] == pytest.approx(.62)


def test_stall_guard_blocks_warmup_stale_price_and_after_a_pause():
    g = StallGuard()
    assert g.reason(T0, T0) == "not started"
    g.beat(T0)
    assert g.reason(T0 + 10, T0 + 10) == "warming up"
    for i in range(1, 20):
        g.beat(T0 + 5 * i)                                          # a healthy loop keeps beating
    assert g.reason(T0 + 95, T0 + 94) is None
    assert g.reason(T0 + 95, T0 + 92) == "stale price" and g.reason(T0 + 95, None) == "stale price"
    g.beat(T0 + 140)                                                # the process slept 45 seconds
    assert g.reason(T0 + 141, T0 + 141) == "warming up"
    for t in range(150, 240, 10):
        g.beat(T0 + t)
    assert g.reason(T0 + 229, T0 + 229) == "warming up" and g.reason(T0 + 231, T0 + 231) is None


def test_market_hours_and_sessions():
    assert market_closed(T0) is None and session(T0) == "ny"
    assert market_closed(T0 + 2 * 86400) == "weekend"               # Saturday
    assert market_closed(T0 + 8 * 3600 + 600) == "daily break"      # 5:10pm New York
    assert market_closed(T0, blackouts=[(T0 - 60, T0 + 60)]) == "scheduled release"


def test_kelly_is_quarter_sized_calibrated_and_capped():
    assert kelly_contracts(.05, .60, .02, 100, .5) == 2              # 0.25 * (0.025 / 0.38) * $100 = $1.64 -> 2 contracts at 62c
    assert kelly_contracts(.20, .60, .02, 1000, 1.0) == 4            # the $3 cap binds
    assert kelly_contracts(.20, .50, .02, 1000, 1.0, Caps(max_dollars=100)) == 5   # the 5-contract cap binds
    assert kelly_contracts(.05, .60, .02, 5, 1.0, Caps(max_dollars=100)) == 0      # 20% of a $5 bankroll buys less than one
    assert kelly_contracts(-.01, .60, .02, 100, .5) == 0 and kelly_contracts(.05, .60, .02, 100, 0) == 0


def test_calibration_starts_at_half_and_only_slowly_believes_results():
    c = Calibration()
    assert c.value == .5
    for _ in range(50):
        c.update(.05, .05)                                           # trades realize exactly the predicted edge
    assert c.value == pytest.approx(.75)
    for _ in range(100):
        c.update(.05, -.10)
    assert c.value < .5                                              # losing trades shrink the size


# ---- runner on fake feeds ----------------------------------------------------------------------
class Fake:
    def __init__(self):
        self.t, self.spot, self.bid, self.ask, self.result, self.rng = T0, 100.0, .49, .51, None, random.Random(1)
        self.close, self.strike = T0 + 3 * 3600 + 900, 100.0

    def clock(self):
        return self.t

    def tick(self, n=1):
        for _ in range(n):
            self.t += 1
            self.spot *= math.exp(self.rng.gauss(0, 1e-4))

    def _m(self):
        return {"ticker": "KXGOLD15M-X", "series": "KXGOLD15M", "strike": self.strike, "close": self.close, "yes_bid": self.bid, "yes_ask": self.ask,
                "status": "open", "result": self.result, "settle": self.spot}

    def open_markets(self, s): return [self._m()]
    def quotes(self, tickers): return {"KXGOLD15M-X": self._m()}
    def market(self, t): return self._m()
    def prices(self, syms): return {s: (self.spot, self.t) for s in syms}


def warm(r, f):
    for _ in range(95):                                              # the loop keeps running through the 90-second warm-up
        f.t += 1                                                     # price flat at the strike: fair value 50c, quote 49/51, no edge
        assert r.step() == []


@pytest.fixture
def run(tmp_path):
    f = Fake()
    r = Runner(tmp_path / "p.sqlite", f, f, series={"KXGOLD15M": ("cmdty", "Metal.XAU/USD")}, clock=f.clock)
    for _ in range(3 * 3600 + 200):                                  # three hours of live prices; now 11m40s before the close
        f.tick()
        r.vol["KXGOLD15M"].add(f.t, f.spot)
    f.strike = f.spot                                                # the window opens at the current price, as on Kalshi
    return r, f, tmp_path / "p.sqlite"


def test_runner_logs_every_tick_and_enters_once_per_window(run):
    r, f, db = run
    assert r.step() == []                                            # first loop: warming up, logged, no entry
    assert r.db.execute("SELECT decision FROM ticks").fetchall() == [("warming up",)]
    warm(r, f)
    f.spot, f.bid, f.ask = f.strike * 1.003, .60, .62                # price well above the strike, Kalshi still at 62c
    assert r.step() == ["KXGOLD15M-X"]
    f.tick()
    assert r.step() == []                                            # same window: never a second entry
    assert r.db.execute("SELECT decision FROM ticks ORDER BY ts DESC LIMIT 1").fetchone()[0] == "already entered this window"
    side, ask, n, fee = r.db.execute("SELECT side, ask, count, fee FROM fills").fetchone()
    assert side == "yes" and ask == .62 and 1 <= n <= 5 and fee == taker_fee(n, .62) and n * (ask) + fee <= 3.0 + 1e-9
    f.t, f.result = f.close + 120, "yes"
    assert r.settle() == 1
    pnl, slip = r.db.execute("SELECT pnl, pnl_slip FROM fills").fetchone()
    assert pnl == pytest.approx(n * .38 - fee) and slip < pnl          # one cent of slippage costs money
    assert "Settled paper fills: 1" in report(db) and "KXGOLD15M" in report(db)


def test_runner_never_enters_on_a_stale_price_or_a_closed_market(run):
    r, f, db = run
    r.step(); warm(r, f)
    f.spot, f.bid, f.ask = f.strike * 1.003, .60, .62
    stale = lambda syms: {s: (f.spot, f.t - 5) for s in syms}
    f.prices, keep = stale, f.prices
    f.t += 1
    assert r.step() == [] and r.db.execute("SELECT decision FROM ticks ORDER BY ts DESC LIMIT 1").fetchone()[0] == "stale price"
    f.prices = keep
    r.blackouts = [(f.t - 10, f.t + 600)]
    f.tick()
    assert r.step() == [] and r.db.execute("SELECT decision FROM ticks ORDER BY ts DESC LIMIT 1").fetchone()[0] == "scheduled release"


def test_grader_numbers():
    s = stats([(.62, 2, .7, 1, .72, .70), (.62, 2, .7, 0, -1.28, -1.30), (.62, 2, .7, 1, .72, .70)])
    assert s["bets"] == 3 and s["win_rate"] == pytest.approx(2 / 3) and s["break_even"] == pytest.approx(.62)
    assert s["pnl"] == pytest.approx(.16) and s["roi"] == pytest.approx(.16 / 3.72) and s["max_drawdown"] == pytest.approx(-1.28)
    assert s["brier"] == pytest.approx((.09 + .49 + .09) / 3) and s["roi_slip"] < s["roi"]


def test_package_has_no_order_or_account_code():
    import pathlib
    src = "".join(p.read_text() for p in pathlib.Path("kil_capital/gauss15m").glob("*.py")).lower()
    for word in ("portfolio/orders", "api_key", "private_key", "client_order_id", "requests.post", "method=\"post\""):
        assert word not in src, word
