"""Read-only data for the 15-minute paper runner: Kalshi's public quotes and Pyth prices.  No account, no orders.

Pyth is the settlement source for every market here, so it is the only feed with no basis.  Its price endpoint
answered "unauthorized" from the build session, so the address and an optional access token are settings
(PYTH_URL, PYTH_TOKEN) and the response shape below is UNVERIFIED against a live reply: check it with
`python -m kil_capital.gauss15m.paper --check` before trusting a run.
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
PYTH = "https://hermes.pyth.network"

# series -> (kind, Pyth symbol).  From the audit of active 15-minute series, 2026-12-17.
SERIES = {
    "KXGOLD15M": ("cmdty", "Metal.XAU/USD"), "KXSILVER15M": ("cmdty", "Metal.XAG/USD"),
    "KXPLATINUM15M": ("cmdty", "Metal.XPT/USD"), "KXPALLADIUM15M": ("cmdty", "Metal.XPD/USD"),
    "KXWTI15M": ("cmdty", "Commodities.Index.PYTHOIL/USD"), "KXCOPPER15M": ("cmdty", "Commodities.Index.COPPER/USD"),
    "KXEURUSD15M": ("fx", "FX.EUR/USD"), "KXUSDJPY15M": ("fx", "FX.USD/JPY"), "KXGBPUSD15M": ("fx", "FX.GBP/USD"),
    "KXAUDUSD15M": ("fx", "FX.AUD/USD"), "KXUSDCAD15M": ("fx", "FX.USD/CAD"), "KXUSDMXN15M": ("fx", "FX.USD/MXN"),
}
# Not mapped yet: KXBRENT15M and KXNATGAS15M (Pyth lists dated futures for them; the exact settlement symbol must be
# read from each market's rules), and the four Treasury-yield series.


def _get(url: str, headers=None, timeout: float = 10.0):
    req = urllib.request.Request(url, headers={"User-Agent": "kil-capital-paper", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _ts(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


class KalshiQuotes:
    """Top of book for the open 15-minute market of each series, from the public market endpoint."""

    def __init__(self, base: str = KALSHI, get=_get):
        self.base, self.get = base, get

    def open_markets(self, series: str) -> list[dict]:
        r = self.get(f"{self.base}/markets?" + urllib.parse.urlencode({"series_ticker": series, "status": "open", "limit": 20}))
        return [self.parse(m) for m in r.get("markets", []) if m.get("floor_strike") is not None]

    def quotes(self, tickers: list[str]) -> dict[str, dict]:
        if not tickers:
            return {}
        r = self.get(f"{self.base}/markets?" + urllib.parse.urlencode({"tickers": ",".join(tickers), "limit": len(tickers)}))
        return {m["ticker"]: self.parse(m) for m in r.get("markets", [])}

    def market(self, ticker: str) -> dict:
        return self.parse(self.get(f"{self.base}/markets/{ticker}")["market"])

    @staticmethod
    def parse(m: dict) -> dict:
        f = lambda k: float(m[k]) if m.get(k) not in (None, "") else None
        return {"ticker": m["ticker"], "series": m["ticker"].split("-")[0], "strike": f("floor_strike"), "close": _ts(m["close_time"]),
                "yes_bid": f("yes_bid_dollars"), "yes_ask": f("yes_ask_dollars"), "status": m.get("status"),
                "result": m.get("result") or None, "settle": f("expiration_value")}


class PythFeed:
    """Latest Pyth price per symbol.  `prices()` returns {symbol: (price, publish_time)}."""

    def __init__(self, base: str = PYTH, token: str | None = None, get=_get):
        self.base, self.get, self.ids = base.rstrip("/"), get, {}
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def resolve(self, symbols: list[str]) -> None:
        for s in symbols:
            if s in self.ids:
                continue
            q = s.split(".")[-1].split("/")[0]
            for row in self.get(f"{self.base}/v2/price_feeds?" + urllib.parse.urlencode({"query": q}), self.headers):
                if row.get("attributes", {}).get("symbol") == s:
                    self.ids[s] = row["id"]
            if s not in self.ids:
                raise LookupError(f"Pyth has no feed named {s}")

    def prices(self, symbols: list[str]) -> dict[str, tuple[float, float]]:
        self.resolve(symbols)
        qs = "&".join("ids[]=" + self.ids[s] for s in symbols) + "&parsed=true"
        back = {v: k for k, v in self.ids.items()}
        out = {}
        for row in self.get(f"{self.base}/v2/updates/price/latest?{qs}", self.headers).get("parsed", []):
            p = row["price"]
            out[back[row["id"]]] = (int(p["price"]) * 10 ** int(p["expo"]), float(p["publish_time"]))
        return out


def now() -> float:
    return time.time()
