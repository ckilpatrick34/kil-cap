"""Live-vol mid-band taker for Kalshi 15-minute up/down markets (commodities, FX, rates).

Every one of these markets settles on Pyth: YES if the Pyth 1-minute candle close at the end of the window is at or
above the Pyth price at the start (the strike, `floor_strike`).  One strike per window, so there is no ladder.

This module is pure: prices in, decisions out.  It reads nothing and sends nothing.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
TAKER_RATE = 0.07


def taker_fee(count: int, price: float) -> float:
    """Kalshi taker fee in dollars for one order: 7% x contracts x P x (1-P), rounded up to the cent."""
    return math.ceil(round(TAKER_RATE * count * price * (1 - price) * 100, 6)) / 100


# ---- volatility --------------------------------------------------------------------------------
class VolEngine:
    """Realized volatility per square-root second, from rolling 1-, 5- and 15-minute log returns of the live price.
    Nothing static: with too little live history it returns None and the caller must not trade."""
    HORIZONS = ((60, 900, .5), (300, 3600, .3), (900, 3 * 3600, .2))    # (bar seconds, lookback seconds, weight)

    def __init__(self, min_returns: int = 10):
        self.ticks: deque[tuple[float, float]] = deque()
        self.min_returns = min_returns

    def add(self, ts: float, price: float) -> None:
        if price > 0 and (not self.ticks or ts > self.ticks[-1][0]):
            self.ticks.append((ts, price))
            while self.ticks and self.ticks[0][0] < ts - 3 * 3600 - 900:
                self.ticks.popleft()

    def _sigma(self, now: float, bar: int, look: int):
        """Std of non-overlapping `bar`-second log returns over the last `look` seconds, per sqrt-second."""
        closes, edge, last = [], math.floor(now / bar) * bar - look, None
        for ts, p in self.ticks:
            if ts < edge:
                last = p
                continue
            while ts >= edge + bar:                               # this tick starts a later bar: close the earlier ones
                if last is not None:
                    closes.append(last)
                edge += bar
            last = p
        r = [math.log(b / a) for a, b in zip(closes, closes[1:])]
        if len(r) < 2:
            return None, len(r)
        m = sum(r) / len(r)
        return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1) / bar), len(r)

    def sigma(self, now: float):
        """Weighted blend of the horizons that have data.  Needs `min_returns` one-minute returns at least."""
        got = []
        for bar, look, w in self.HORIZONS:
            s, n = self._sigma(now, bar, look)
            if bar == 60 and (s is None or n < self.min_returns):
                return None
            if s is not None and s > 0 and n >= 3:
                got.append((s, w))
        if not got:
            return None
        return math.sqrt(sum(w * s * s for s, w in got) / sum(w for _, w in got))


# ---- stall guard -------------------------------------------------------------------------------
class StallGuard:
    """Blocks entries when the price is stale, right after start, or after the process itself was paused."""

    def __init__(self, max_age: float = 2.0, max_pause: float = 30.0, cooldown: float = 90.0):
        self.max_age, self.max_pause, self.cooldown = max_age, max_pause, cooldown
        self.last_beat = None
        self.blocked_until = None

    def beat(self, now: float) -> None:
        """Call once per loop.  The first call starts the warm-up; a long gap between calls starts a cooldown."""
        if self.last_beat is None or now - self.last_beat > self.max_pause:
            self.blocked_until = now + self.cooldown
        self.last_beat = now

    def reason(self, now: float, price_ts):
        """None if entries are allowed, else why not."""
        if self.blocked_until is None:
            return "not started"
        if now < self.blocked_until:
            return "warming up"
        if price_ts is None or now - price_ts > self.max_age:
            return "stale price"
        return None


# ---- sessions ----------------------------------------------------------------------------------
def session(ts: float) -> str:
    h = datetime.fromtimestamp(ts, ZoneInfo("UTC")).hour
    return "asia" if h < 7 else "london" if h < 12 else "ny" if h < 21 else "late"


def market_closed(ts: float, blackouts=()) -> str | None:
    """Why the underlying is not trading normally right now, or None.  FX and metals shut from Friday 5pm to Sunday
    6pm New York and pause 5-6pm New York each day.  `blackouts` are (start, end) times around scheduled releases."""
    d = datetime.fromtimestamp(ts, NY)
    mins = d.hour * 60 + d.minute
    if d.weekday() == 5 or (d.weekday() == 4 and mins >= 17 * 60) or (d.weekday() == 6 and mins < 18 * 60):
        return "weekend"
    if 17 * 60 <= mins < 18 * 60:
        return "daily break"
    if any(a <= ts < b for a, b in blackouts):
        return "scheduled release"
    return None


# ---- pricing -----------------------------------------------------------------------------------
def _phi(x: float) -> float:
    return .5 * (1 + math.erf(x / math.sqrt(2)))


def _t_cdf(x: float, df: int) -> float:
    """Student-t CDF by numerical integration (df >= 3), for the fat-tail variant."""
    c = math.gamma((df + 1) / 2) / (math.sqrt(df * math.pi) * math.gamma(df / 2))
    n, a = 400, abs(x)
    h = a / n if a else 0.0
    area = sum(c * (1 + ((i + .5) * h) ** 2 / df) ** (-(df + 1) / 2) for i in range(n)) * h
    return .5 + area if x >= 0 else .5 - area


def model_prob(spot: float, strike: float, tau: float, sigma: float, df: int | None = None, basis: float = 0.0) -> float:
    """P(settlement price >= strike).  `sigma` is per sqrt-second, `tau` seconds to close.  `basis` is added to the
    feed price to turn it into the settlement reference (zero when the feed IS the settlement feed).
    df=None is Gaussian; df=4 (say) is a Student-t with the same variance, which puts more weight in the tails."""
    s = spot + basis
    if s <= 0 or strike <= 0:
        raise ValueError("prices must be positive")
    if tau <= 0 or sigma <= 0:
        return 1.0 if s >= strike else 0.0
    z = math.log(s / strike) / (sigma * math.sqrt(tau))
    if df is None:
        return _phi(z)
    return _t_cdf(z * math.sqrt(df / (df - 2)), df)


@dataclass
class Rules:
    tau_min: float = 300.0           # enter 5 to 14.5 minutes before close
    tau_max: float = 870.0
    ask_min: float = 0.45            # mid-band only
    ask_max: float = 0.80
    max_spread: float = 0.03
    min_edge: float = 0.03           # after the exact taker fee
    df: int | None = None            # None = Gaussian


def pick(yes_bid: float, yes_ask: float, spot: float, strike: float, tau: float, sigma, rules: Rules = Rules(),
         basis: float = 0.0, count: int = 1):
    """The one decision.  Returns (trade, reason): trade is a dict for the better side, or None with why not."""
    if sigma is None:
        return None, "no live volatility yet"
    if not (rules.tau_min <= tau < rules.tau_max):
        return None, "outside the entry window"
    if not (0 < yes_bid < yes_ask < 1):
        return None, "no two-sided quote"
    if yes_ask - yes_bid > rules.max_spread + 1e-9:
        return None, "spread too wide"
    p = model_prob(spot, strike, tau, sigma, rules.df, basis)
    best = None
    for side, ask, prob in (("yes", yes_ask, p), ("no", round(1 - yes_bid, 4), 1 - p)):
        if not (rules.ask_min <= ask < rules.ask_max):
            continue
        fee = taker_fee(count, ask) / count
        edge = prob - ask - fee
        if edge >= rules.min_edge - 1e-12 and (best is None or edge > best["edge"]):
            best = {"side": side, "ask": ask, "prob": prob, "fee": fee, "edge": edge, "model_yes": p}
    return (best, None) if best else (None, "no side has enough edge in the mid band")


# ---- sizing ------------------------------------------------------------------------------------
@dataclass
class Calibration:
    """How much of the model's edge to believe.  Starts at 0.5 and moves toward realized/predicted edge as trades
    settle; `prior_n` trades' worth of weight stays on the starting value so a lucky start cannot inflate size."""
    start: float = 0.5
    prior_n: float = 50.0
    n: int = 0
    predicted: float = 0.0
    realized: float = 0.0

    def update(self, edge: float, pnl_per_contract: float) -> None:
        self.n += 1
        self.predicted += edge
        self.realized += pnl_per_contract

    @property
    def value(self) -> float:
        if self.predicted <= 0:
            return self.start
        ratio = max(0.0, min(1.0, self.realized / self.predicted))
        return (self.prior_n * self.start + self.n * ratio) / (self.prior_n + self.n)


@dataclass
class Caps:
    kelly_fraction: float = 0.25
    max_bankroll_share: float = 0.20
    max_dollars: float = 3.0
    max_contracts: int = 5


def kelly_contracts(edge: float, ask: float, fee: float, bankroll: float, calib: float, caps: Caps | None = None) -> int:
    """Quarter-Kelly contracts for a binary bought at `ask` + `fee`, using the calibrated edge, under every cap."""
    caps = caps or Caps()
    cost = ask + fee
    e = edge * calib
    if e <= 0 or bankroll <= 0 or not 0 < cost < 1:
        return 0
    dollars = caps.kelly_fraction * (e / (1 - cost)) * bankroll           # Kelly fraction for a binary: edge / (1 - cost)
    dollars = min(dollars, caps.max_bankroll_share * bankroll, caps.max_dollars)
    return max(0, min(caps.max_contracts, int(dollars / cost)))
