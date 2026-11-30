"""Desk gate: league x market desks whose live track lost money are hidden from recommendations.

Why (state.json track on Nov 30, 2026): NHL picks were priced with the +/-1.5 puck line as the expected margin
(fixed in model.book_margin), and CBB totals / CBB moneylines lost about half their stake in the 3-10c and 10c+
edge buckets with negative CLV.

How it works
  * A gated desk is still priced, still logged to the track record and still graded.  Its contracts carry
    `gated` (the reason) and `tradeable=False`, so they never reach the picks, the slate, the Top 5, the parlays
    or the paper autotracker.
  * A gated desk comes back on its own once its track rows logged since GATE_SINCE (i.e. made by the current
    model) clear the bar fixed here in advance: >= 200 graded, mean CLV > 0 and ROI > 0.
  * KIL_UNGATE="nhl:winner,cbb:total" (or "all") overrides the gate by hand; KIL_GATE_SINCE (unix seconds)
    moves the start of the evidence window."""
from __future__ import annotations

import os

GATED = {("nhl", k) for k in ("winner", "spread", "total", "team_total")} | {("cbb", "total"), ("cbb", "winner")}
BAR = {"n": 200, "clv": 0.0, "roi": 0.0}
GATE_SINCE = 1796018400.0            # 2026-11-30 00:00 CT: the NHL margin fix and this gate ship together


def _since() -> float:
    try:
        return float(os.environ.get("KIL_GATE_SINCE", GATE_SINCE))
    except ValueError:
        return GATE_SINCE


def _overrides() -> set:
    raw = os.environ.get("KIL_UNGATE", "").strip().lower()
    if raw == "all":
        return set(GATED)
    return {tuple(x.split(":", 1)) for x in raw.split(",") if ":" in x}


def table(rows: dict | list, since: float | None = None) -> dict:
    """Gate status for every gated desk from the track rows (Track.rows)."""
    since = _since() if since is None else since
    vals = rows.values() if isinstance(rows, dict) else rows
    out, over = {}, _overrides()
    for desk in sorted(GATED):
        g = [r for r in vals if (r.get("league"), r.get("kind")) == desk and r.get("result") is not None
             and (r.get("logged") or 0) >= since]
        staked = sum(r.get("price") or 0 for r in g)
        clv = [r["clv"] for r in g if r.get("clv") is not None]
        n, roi = len(g), (sum(r.get("pnl") or 0 for r in g) / staked if staked else None)
        mclv = sum(clv) / len(clv) if clv else None
        passed = n >= BAR["n"] and mclv is not None and mclv > BAR["clv"] and roi is not None and roi > BAR["roi"]
        gated = not passed and desk not in over
        out[desk] = {"league": desk[0], "kind": desk[1], "gated": gated, "n": n,
                     "clv": None if mclv is None else round(mclv, 4), "roi": None if roi is None else round(roi, 4),
                     "reason": (f"on hold: losing track record; returns at {BAR['n']}+ graded with CLV > 0 and "
                                f"ROI > 0 ({n} graded so far)") if gated else None}
    return out


def reason(tab: dict, league: str, kind: str) -> str | None:
    s = tab.get((league, kind))
    return s["reason"] if s and s["gated"] else None


def summary(tab: dict) -> list:
    return [v for _, v in sorted(tab.items())]
