"""Grade the paper runner's settled fills.

    python -m kil_capital.gauss15m.grade --db data/gauss15m.sqlite
"""
from __future__ import annotations

import argparse
import math
import sqlite3


def stats(rows):
    """rows: (cost per contract incl. fee, count, prob, win, pnl, pnl_slip), in time order."""
    if not rows:
        return None
    n = len(rows)
    staked = sum(c * k for c, k, *_ in rows)
    pnl, slip = sum(r[4] for r in rows), sum(r[5] for r in rows)
    eq = peak = dd = 0.0
    for r in rows:
        eq += r[4]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    per = [r[4] / (r[0] * r[1]) for r in rows]
    m = sum(per) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in per) / (n - 1)) if n > 1 else 0.0
    return {"bets": n, "win_rate": sum(r[3] for r in rows) / n, "break_even": sum(r[0] for r in rows) / n, "staked": staked, "pnl": pnl,
            "roi": pnl / staked if staked else 0.0, "pnl_slip": slip, "roi_slip": slip / staked if staked else 0.0,
            "brier": sum((r[2] - r[3]) ** 2 for r in rows) / n, "max_drawdown": dd, "t": m / sd * math.sqrt(n) if sd else 0.0}


def tau_bucket(tau):
    return "5-8 min" if tau < 480 else "8-11 min" if tau < 660 else "11-14.5 min"


def report(db) -> str:
    con = sqlite3.connect(db)
    R = con.execute("SELECT series, kind, session, tau, ask + fee / count, count, prob, result = side, pnl, pnl_slip FROM fills "
                    "WHERE result IS NOT NULL ORDER BY ts").fetchall()
    pending = con.execute("SELECT COUNT(*) FROM fills WHERE result IS NULL").fetchone()[0]
    L = [f"Settled paper fills: {len(R)}.  Waiting to settle: {pending}.", ""]
    if not R:
        return "\n".join(L + ["Nothing to grade yet."])
    head = "| Group | Bets | Won | Break-even | Net P&L | ROI | ROI at +1c | Brier | Max drawdown | t |\n|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    def line(name, rows):
        s = stats([r[4:] for r in rows])
        return (f"| {name} | {s['bets']} | {s['win_rate']:.1%} | {s['break_even']:.1%} | ${s['pnl']:+.2f} | {s['roi']:+.1%} | {s['roi_slip']:+.1%} | "
                f"{s['brier']:.3f} | ${s['max_drawdown']:.2f} | {s['t']:+.1f} |")
    L += [head, line("All", R)]
    for title, key in (("By market", lambda r: r[0]), ("By kind", lambda r: r[1]), ("By session", lambda r: r[2]), ("By time left", lambda r: tau_bucket(r[3]))):
        L += ["", f"**{title}**", "", head] + [line(k, [r for r in R if key(r) == k]) for k in sorted({key(r) for r in R})]
    L += ["", "Win rate must beat break-even (the average price paid including the fee) for the strategy to make money.",
          "A t above about 2 on a few hundred bets is the least that should be asked before real money."]
    return "\n".join(L)


if __name__ == "__main__":  # pragma: no cover
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/gauss15m.sqlite")
    print(report(ap.parse_args().db))
