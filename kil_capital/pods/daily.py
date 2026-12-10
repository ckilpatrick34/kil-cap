"""Run the pod fund once, without a person or a browser: mark the book on real prices, let switched-on strategies
rebalance, apply the monthly capital rule, and write the daily report.  A scheduled GitHub workflow runs this on
trading days so the paper record builds whether or not anyone's computer is on.

    python -m kil_capital.pods.daily BOOK_DIR

BOOK_DIR holds pods.json (the book), pod_reports/ and, when something needs a person, alerts.md.
Paper only: it reads public prices and writes files.  No brokerage, no keys, no orders outside this book.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .engine import OrderError, PodFund

CONFIG = Path(__file__).resolve().parent / "cloud.json"


def run(book, fund=None, config=None):
    book = Path(book)
    cfg = json.loads(CONFIG.read_text()) if config is None else config
    f = fund or PodFund(book / "pods.json")
    f.refresh(force=True)
    if not f.px:
        raise SystemExit(f"No prices: {f.error}")
    for sid in cfg.get("strategies", []):                        # only rules that passed their backtest can be switched on
        if not f.S["auto"].get(sid, {}).get("on"):
            try:
                f.set_strategy(sid, True)
            except OrderError as e:
                f.S["log"].insert(0, {"t": f._stamp(), "x": f"Cloud run could not switch on {sid}: {e}"})
    today = f._today()
    if cfg.get("allocate_monthly") and f.market_open() and (f.S.get("alloc_last") or "")[:7] != today[:7] and f.allocation()["ready"]:
        f.apply_allocation()
    snap = f.snapshot(fresh=False)
    out = book / "pod_reports"
    out.mkdir(parents=True, exist_ok=True)
    rep = f.report(fresh=False)
    (out / f"{today}.md").write_text(rep)
    (book / "latest.md").write_text(rep)
    # things a person should hear about, each told once
    found = [a[1] for a in snap["alerts"] if a[0] == "no"]
    found += [f"Order blocked by the checks: {c['side']} {c['qty']:g} {c['sym']} in {c['pod']} ({', '.join(c['fails'])})"
              for c in snap["clear"] if not c["ok"] and c["t"][:10] == today]
    if f.error:
        found.append(f"Price feed problem, running on the last good prices: {f.error}")
    seen = f.S.setdefault("alerted", [])
    new = [x for x in found if f"{today} {x}" not in seen]
    seen[:0] = [f"{today} {x}" for x in new]
    del seen[200:]
    f._save()
    alerts = book / "alerts.md"
    if new:
        alerts.write_text(f"NAV ${snap['nav']:,.0f}, written {snap['asof']} New York time. Paper money.\n\n" + "\n".join(f"- {x}" for x in new) + "\n")
    elif alerts.exists():
        alerts.unlink()
    return new


if __name__ == "__main__":  # pragma: no cover
    print("\n".join(run(sys.argv[1] if len(sys.argv) > 1 else "book")) or "No new alerts.")
