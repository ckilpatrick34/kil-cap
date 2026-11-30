from kil_capital.sports import gate as G
from kil_capital.sports.track import Track

SINCE = G.GATE_SINCE


def rows(desk, n, clv, pnl, logged=SINCE + 60):
    lg, kind = desk
    return [{"league": lg, "kind": kind, "result": "W" if pnl > 0 else "L", "price": 0.5, "pnl": pnl,
             "clv": clv, "logged": logged} for _ in range(n)]


def test_losing_desks_are_gated_by_default(monkeypatch):
    monkeypatch.delenv("KIL_UNGATE", raising=False)
    tab = G.table([])
    for desk in [("nhl", "winner"), ("nhl", "spread"), ("nhl", "total"), ("cbb", "total"), ("cbb", "winner")]:
        assert G.reason(tab, *desk)
    assert G.reason(tab, "cbb", "spread") is None and G.reason(tab, "nba", "winner") is None


def test_desk_returns_only_after_clearing_the_bar(monkeypatch):
    monkeypatch.delenv("KIL_UNGATE", raising=False)
    d = ("cbb", "total")
    assert G.reason(G.table(rows(d, 199, 0.01, 0.1)), *d)            # too few
    assert G.reason(G.table(rows(d, 250, -0.01, 0.1)), *d)           # CLV not positive
    assert G.reason(G.table(rows(d, 250, 0.01, -0.1)), *d)           # losing
    assert G.reason(G.table(rows(d, 250, 0.01, 0.1)), *d) is None    # clears 200 / CLV>0 / ROI>0


def test_rows_from_before_the_fix_do_not_count(monkeypatch):
    monkeypatch.delenv("KIL_UNGATE", raising=False)
    d = ("nhl", "winner")
    tab = G.table(rows(d, 500, 0.02, 0.2, logged=SINCE - 3600))
    assert G.reason(tab, *d) and tab[d]["n"] == 0


def test_manual_override(monkeypatch):
    monkeypatch.setenv("KIL_UNGATE", "nhl:winner")
    tab = G.table([])
    assert G.reason(tab, "nhl", "winner") is None and G.reason(tab, "nhl", "spread")
    monkeypatch.setenv("KIL_UNGATE", "all")
    assert not any(v["gated"] for v in G.table([]).values())


def test_slate_keeps_logging_but_never_signals_gated_desks():
    import inspect
    from kil_capital.sports import slate
    src = inspect.getsource(slate.Slate.refresh) if hasattr(slate, "Slate") else inspect.getsource(slate)
    assert "self.track.record(sig" in src and "if not held:" in src and "tradeable=would and not held" in src


def test_track_summary_reports_clv(tmp_path):
    t = Track(tmp_path / "t.json")
    t.rows = {"a": {"league": "nba", "kind": "winner", "bucket": "3-5c", "result": "W", "fair": .5, "price": .4,
                    "pnl": .6, "clv": 0.02},
              "b": {"league": "nba", "kind": "winner", "bucket": "3-5c", "result": "L", "fair": .5, "price": .4,
                    "pnl": -.4, "clv": -0.04},
              "c": {"league": "nba", "kind": "winner", "bucket": "3-5c", "result": None, "fair": .5, "price": .4}}
    tot = t.summary()["total"]
    assert tot["clv_n"] == 2 and tot["avg_clv"] == -0.01 and tot["clv_beat"] == 0.5
