"""Injury / lineup / line-move flags from free data already in the pipeline (ESPN summary + ESPN open/close odds).

Nothing here is a news feed.  Two public signals stand in for "the market knows something our ratings don't":
  * the sportsbook line moved sharply from its open (spread / total points, or NHL moneyline probability), and
  * players listed Questionable / Day-to-day / Game-time on ESPN (status unknown until tip).
A sharp move HOLDS the game's picks (priced, logged, graded, never recommended) until a human verifies the news;
unresolved statuses only warn.  Thresholds are fixed here, not fitted."""
from __future__ import annotations

from .model import devig

SPREAD_MOVE = {"nba": 2.0, "cbb": 2.0, "nfl": 2.0, "cfb": 3.0}       # points of spread move that holds a game
TOTAL_MOVE = {"nba": 4.0, "cbb": 4.0, "nfl": 3.0, "cfb": 4.0, "nhl": 0.5}
ML_MOVE = 0.06                                                      # de-vigged win-prob move (NHL has no spread)
UNSURE = ("questionable", "day-to-day", "game-time decision", "gtd", "probable")


def _move(a, b):
    return None if a is None or b is None else round(float(b) - float(a), 3)


def flags(league: str, odds: dict | None, summary: dict | None) -> dict:
    odds, out = odds or {}, {"spread_move": None, "total_move": None, "prob_move": None, "unsure": [], "hold": None}
    out["total_move"] = _move(odds.get("total_open"), odds.get("total"))
    if league != "nhl":                                         # NHL "spread" is the fixed +/-1.5 puck line
        out["spread_move"] = _move(odds.get("spread_open"), odds.get("spread_home"))
    p0 = devig(odds.get("ml_home_open"), odds.get("ml_away_open"))
    p1 = devig(odds.get("ml_home"), odds.get("ml_away"))
    out["prob_move"] = _move(p0, p1)
    why = []
    sm, tm, pm = out["spread_move"], out["total_move"], out["prob_move"]
    if sm is not None and league in SPREAD_MOVE and abs(sm) >= SPREAD_MOVE[league]:
        why.append(f"spread moved {sm:+g} since open")
    if tm is not None and league in TOTAL_MOVE and abs(tm) >= TOTAL_MOVE[league]:
        why.append(f"total moved {tm:+g} since open")
    if pm is not None and abs(pm) >= ML_MOVE:
        why.append(f"moneyline moved {pm * 100:+.0f} pts of win chance since open")
    if why:
        out["hold"] = "verify news: " + "; ".join(why)
    for team in (summary or {}).get("injuries") or []:
        abbr = (team.get("team") or {}).get("abbreviation") or "?"
        for inj in team.get("injuries") or []:
            st = (inj.get("status") or "").lower()
            if st in UNSURE:
                out["unsure"].append(f"{abbr}: {(inj.get('athlete') or {}).get('displayName', '?')} ({st})")
    return out
