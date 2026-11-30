"""Injury / lineup / line-move flags from free data already in the pipeline (ESPN summary + ESPN open/close odds).

Nothing here is a news feed.  Two public signals stand in for "the market knows something our ratings don't":
  * the sportsbook line moved sharply from its open (spread / total points, or NHL moneyline probability), and
  * players listed Questionable / Day-to-day / Game-time on ESPN (status unknown until tip).
A sharp move HOLDS only the picks it moved AGAINST (priced, logged, graded, never recommended) until a human verifies
the news; picks the market moved WITH stay live, and the move is still recorded on the game flags.  Backtest
(research/sharp_move_hold, Nov 30 2026): adverse moves lost ~10% on Kalshi, moves with the pick ~broke even.
Unresolved statuses only warn.  Thresholds are fixed here, not fitted.

Signs: spread_move = spread_home - spread_home_open (> 0: home less favoured = AGAINST home, WITH away);
total_move = total - total_open (> 0: AGAINST under, WITH over); prob_move = p_home - p_home_open (< 0: AGAINST home)."""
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
    if why:   # game-level text kept for the site; pick_hold() decides which side is actually held
        out["hold"] = "verify news: " + "; ".join(why) + " (" + ", ".join(_held_sides(league, out)) + " picks held)"
    for team in (summary or {}).get("injuries") or []:
        abbr = (team.get("team") or {}).get("abbreviation") or "?"
        for inj in team.get("injuries") or []:
            st = (inj.get("status") or "").lower()
            if st in UNSURE:
                out["unsure"].append(f"{abbr}: {(inj.get('athlete') or {}).get('displayName', '?')} ({st})")
    return out


def _sharp(league: str, flags: dict) -> dict:
    """Moves past the hold thresholds: {"spread": move, "total": move, "prob": move} (only the sharp ones)."""
    sm, tm, pm = (flags or {}).get("spread_move"), (flags or {}).get("total_move"), (flags or {}).get("prob_move")
    out = {}
    if sm is not None and league in SPREAD_MOVE and abs(sm) >= SPREAD_MOVE[league]:
        out["spread"] = sm
    if tm is not None and league in TOTAL_MOVE and abs(tm) >= TOTAL_MOVE[league]:
        out["total"] = tm
    if pm is not None and abs(pm) >= ML_MOVE:
        out["prob"] = pm
    return out


def _held_sides(league: str, flags: dict) -> list[str]:
    sh, out = _sharp(league, flags), []
    for k, label in (("spread", "spread"), ("prob", "moneyline")):
        if k in sh:
            # spread up / prob down = market moved toward away -> home picks held
            team = "home" if (sh[k] > 0 if k == "spread" else sh[k] < 0) else "away"
            out.append(f"{team} {label}")
    if "total" in sh:
        out.append("under" if sh["total"] > 0 else "over")
    return out


def pick_hold(league: str, flags: dict | None, kind: str, team: str | None, side: str) -> str | None:
    """Hold reason if a sharp move went AGAINST this pick, else None.
    kind: winner / spread / total / team_total (slate.py contracts); team: "home"/"away" (winner/spread/team_total);
    side: "yes"/"no" bought.  Winner/spread picks react to spread and moneyline moves on the team they back;
    total/team_total picks react to the game-total move (YES = over, NO = under)."""
    sh = _sharp(league, flags or {})
    if not sh:
        return None
    why = []
    if kind in ("winner", "spread") and team in ("home", "away"):
        backs = team if side == "yes" else ("away" if team == "home" else "home")
        sgn = 1 if backs == "home" else -1
        if "spread" in sh and sh["spread"] * sgn > 0:       # home spread rose = home less favoured
            why.append(f"spread moved {sh['spread']:+g} against {backs}")
        if "prob" in sh and sh["prob"] * sgn < 0:           # home win prob fell = against home
            why.append(f"moneyline moved {sh['prob'] * 100:+.0f} pts of win chance against {backs}")
    elif kind in ("total", "team_total") and "total" in sh:
        over = side == "yes"
        if (sh["total"] < 0) == over:                       # total fell = against over; rose = against under
            why.append(f"total moved {sh['total']:+g} against the {'over' if over else 'under'}")
    return "verify news: " + "; ".join(why) if why else None
