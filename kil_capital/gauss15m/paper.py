"""Forward paper runner for the 15-minute commodity and FX markets.  It records what the strategy WOULD do on live
quotes and grades it after settlement.  It places no orders and holds no account.

    python -m kil_capital.gauss15m.paper --check          # one read of each feed, to prove the data works
    python -m kil_capital.gauss15m.paper --db data/gauss15m.sqlite
    python -m kil_capital.gauss15m.grade --db data/gauss15m.sqlite

Every loop it logs, per market: the Kalshi quote, the Pyth price, live sigma, the model probability, spread, fee and
the decision.  When the rules say enter, it records ONE simulated immediate-or-cancel fill for that market window
(written before anything else happens, never retried), at the ask and again at the ask + 1 cent.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import time

from .core import Calibration, Caps, Rules, StallGuard, VolEngine, kelly_contracts, market_closed, model_prob, pick, session, taker_fee
from .feeds import SERIES, KalshiQuotes, PythFeed

SCHEMA = """
CREATE TABLE IF NOT EXISTS ticks (ts REAL, ticker TEXT, series TEXT, tau REAL, yes_bid REAL, yes_ask REAL, spread REAL,
  spot REAL, spot_age REAL, strike REAL, sigma REAL, model_yes REAL, side TEXT, edge REAL, fee REAL, decision TEXT);
CREATE TABLE IF NOT EXISTS fills (ticker TEXT PRIMARY KEY, ts REAL, series TEXT, kind TEXT, session TEXT, tau REAL, side TEXT,
  ask REAL, fee REAL, prob REAL, edge REAL, count INTEGER, spot REAL, strike REAL, sigma REAL, close REAL,
  result TEXT, settle REAL, pnl REAL, pnl_slip REAL);
CREATE INDEX IF NOT EXISTS ticks_ticker ON ticks (ticker, ts);
"""


class Runner:
    def __init__(self, db, quotes, feed, series=None, rules=None, caps=None, bankroll=100.0, clock=time.time, blackouts=()):
        self.db = sqlite3.connect(db)
        self.db.executescript(SCHEMA)
        self.quotes, self.feed, self.clock = quotes, feed, clock
        self.series = series or SERIES
        self.rules, self.caps, self.bankroll, self.blackouts = rules or Rules(), caps or Caps(), bankroll, blackouts
        self.vol = {s: VolEngine() for s in self.series}
        self.guard, self.calib = StallGuard(), Calibration()
        self.open: dict[str, dict] = {}                           # series -> current market
        for edge, pnl in self.db.execute("SELECT edge, pnl / count FROM fills WHERE result IS NOT NULL"):
            self.calib.update(edge, pnl)                          # calibration survives a restart

    def discover(self, now):
        for s in self.series:
            m = self.open.get(s)
            if m is None or m["close"] <= now:
                live = [x for x in self.quotes.open_markets(s) if x["close"] > now]
                self.open[s] = min(live, key=lambda x: x["close"]) if live else None

    def step(self):
        """One loop: read prices and quotes, log every market, maybe record one paper fill.  Returns the fills made."""
        now = self.clock()
        self.guard.beat(now)
        self.discover(now)
        live = {s: m for s, m in self.open.items() if m}
        px = self.feed.prices(sorted({self.series[s][1] for s in live})) if live else {}
        q = self.quotes.quotes([m["ticker"] for m in live.values()])
        made = []
        for s, m in live.items():
            kind, sym = self.series[s]
            spot, spot_ts = px.get(sym, (None, None))
            if spot is not None:
                self.vol[s].add(spot_ts, spot)
            cur = q.get(m["ticker"])
            if not cur or spot is None or cur["yes_bid"] is None or cur["yes_ask"] is None:
                continue
            tau, sigma = m["close"] - now, self.vol[s].sigma(now)
            why = self.guard.reason(now, spot_ts) or market_closed(now, self.blackouts)
            trade, reason = (None, why) if why else pick(cur["yes_bid"], cur["yes_ask"], spot, m["strike"], tau, sigma, self.rules)
            my = trade["model_yes"] if trade else (model_prob(spot, m["strike"], tau, sigma, self.rules.df) if sigma and tau > 0 else None)
            decision = "enter" if trade else reason
            if trade and self.db.execute("SELECT 1 FROM fills WHERE ticker = ?", (m["ticker"],)).fetchone():
                trade, decision = None, "already entered this window"
            if trade:
                n = kelly_contracts(trade["edge"], trade["ask"], trade["fee"], self.bankroll, self.calib.value, self.caps)
                if n < 1:
                    trade, decision = None, "size rounds to zero"
                else:                                             # recorded BEFORE anything else: one entry per window, ever
                    self.db.execute("INSERT INTO fills (ticker, ts, series, kind, session, tau, side, ask, fee, prob, edge, count, spot, strike, sigma, close) "
                                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (m["ticker"], now, s, kind, session(now), tau, trade["side"], trade["ask"], taker_fee(n, trade["ask"]), trade["prob"],
                                     trade["edge"], n, spot, m["strike"], sigma, m["close"]))
                    made.append(m["ticker"])
            self.db.execute("INSERT INTO ticks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (now, m["ticker"], s, tau, cur["yes_bid"], cur["yes_ask"], cur["yes_ask"] - cur["yes_bid"], spot, now - spot_ts, m["strike"],
                             sigma, my, trade["side"] if trade else None, trade["edge"] if trade else None, trade["fee"] if trade else None, decision))
        self.db.commit()
        return made

    def settle(self):
        """Grade paper fills whose market has a result.  P&L is after the fee; pnl_slip assumes a fill 1 cent worse."""
        done = 0
        for ticker, side, ask, fee, n, edge in self.db.execute("SELECT ticker, side, ask, fee, count, edge FROM fills WHERE result IS NULL AND close < ?", (self.clock(),)).fetchall():
            m = self.quotes.market(ticker)
            if m["result"] not in ("yes", "no"):
                continue
            win = m["result"] == side
            pnl = n * ((1 if win else 0) - ask) - fee
            slip = n * ((1 if win else 0) - (ask + .01)) - taker_fee(n, min(ask + .01, .99))
            self.db.execute("UPDATE fills SET result = ?, settle = ?, pnl = ?, pnl_slip = ? WHERE ticker = ?", (m["result"], m["settle"], pnl, slip, ticker))
            self.calib.update(edge, pnl / n)
            done += 1
        self.db.commit()
        return done


def main(argv=None):  # pragma: no cover - needs the network
    ap = argparse.ArgumentParser(description="Paper runner for Kalshi 15-minute commodity and FX markets. Places no orders.")
    ap.add_argument("--db", default="data/gauss15m.sqlite")
    ap.add_argument("--check", action="store_true", help="read each feed once and print what came back")
    ap.add_argument("--interval", type=float, default=1.0)
    a = ap.parse_args(argv)
    quotes = KalshiQuotes()
    feed = PythFeed(os.environ.get("PYTH_URL", "https://hermes.pyth.network"), os.environ.get("PYTH_TOKEN"))
    if a.check:
        for s, (kind, sym) in SERIES.items():
            try:
                m = quotes.open_markets(s)
                print(s, sym, "| kalshi:", (m[0]["ticker"], m[0]["yes_bid"], m[0]["yes_ask"], m[0]["strike"]) if m else "no open market", "| pyth:", feed.prices([sym]).get(sym))
            except Exception as e:
                print(s, sym, "FAILED:", type(e).__name__, e)
            time.sleep(.5)
        return
    os.makedirs(os.path.dirname(a.db) or ".", exist_ok=True)
    r, last_settle = Runner(a.db, quotes, feed), 0.0
    while True:
        t = time.time()
        try:
            for x in r.step():
                print(time.strftime("%H:%M:%S"), "paper entry", x, flush=True)
            if t - last_settle > 60:
                last_settle = t
                r.settle()
        except Exception as e:                                    # a failed read is logged and the loop carries on
            print(time.strftime("%H:%M:%S"), "error:", type(e).__name__, e, flush=True)
        time.sleep(max(0.0, a.interval - (time.time() - t)))


if __name__ == "__main__":  # pragma: no cover
    main()
