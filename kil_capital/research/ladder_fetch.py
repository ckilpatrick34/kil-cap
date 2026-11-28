"""One-off data pull for the crypto NO-ladder backtest (runs in GitHub Actions; the cloud box can't reach Kalshi).

Writes ladder_data/:
  markets.jsonl.gz   settled KXBTC/KXBTCD/KXETH markets (strikes, close, result, expiration value)
  quotes.jsonl.gz    per market: 1-minute yes_bid/yes_ask closes for the last 180 minutes before close
  cb_<prod>_60.json  Coinbase hourly candles (3 years), cb_<prod>_1.json 1-minute candles (window days)
Recommend-only research: public endpoints, no keys."""
from __future__ import annotations

import gzip
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

K = "https://api.elections.kalshi.com/trade-api/v2"
CB = "https://api.exchange.coinbase.com"
OUT = Path(os.environ.get("OUT", "ladder_data"))
DAYS = int(os.environ.get("DAYS", "14"))
BAND = float(os.environ.get("BAND", "0.03"))
SERIES = os.environ.get("SERIES", "KXBTC,KXBTCD,KXETH").split(",")
DEADLINE = time.time() + float(os.environ.get("MINUTES", "45")) * 60
http = httpx.Client(timeout=30, headers={"User-Agent": "kil-capital-research"})
_lock, _last = threading.Lock(), [0.0]
GAP = 1 / float(os.environ.get("RPS", "12"))


def get(url, params=None, tries=6):
    d = 1.0
    for i in range(tries):
        with _lock:
            w = GAP - (time.time() - _last[0])
            if w > 0:
                time.sleep(w)
            _last[0] = time.time()
        try:
            r = http.get(url, params=params)
        except httpx.HTTPError:
            time.sleep(d); d *= 2; continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(d); d *= 2; continue
        if r.status_code >= 400:
            return {"_err": r.status_code, "_txt": r.text[:200]}
        return r.json()
    return {"_err": "retries"}


def ts(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def num(x):
    if x is None:
        return None
    if isinstance(x, dict):
        for k in ("close_dollars", "close"):
            if x.get(k) is not None:
                v = float(x[k])
                return v / 100 if k == "close" and v > 1 else v
        return None
    return float(x)


def settled(series, since):
    out = []
    for path in ("/markets", "/historical/markets"):
        cur = None
        while time.time() < DEADLINE:
            p = {"series_ticker": series, "limit": 1000}
            if path == "/markets":
                p["status"] = "settled"
            if cur:
                p["cursor"] = cur
            d = get(K + path, p)
            ms = d.get("markets") or []
            stop = False
            for m in ms:
                ct = ts(m.get("close_time") or "")
                if ct and ct >= since:
                    out.append(m)
                elif ct and ct < since - 2 * 86400:
                    stop = True
            cur = d.get("cursor")
            print(series, path, len(out), d.get("_err", ""), flush=True)
            if not cur or not ms or stop:
                break
    seen, uniq = set(), []
    for m in out:
        if m["ticker"] not in seen:
            seen.add(m["ticker"]); uniq.append(m)
    return uniq


def keep(m):
    ev = m.get("expiration_value")
    try:
        ev = float(str(ev).replace(",", ""))
    except (TypeError, ValueError):
        return False
    lo, hi = m.get("floor_strike"), m.get("cap_strike")
    k = lo if lo is not None else hi
    if lo is not None and hi is not None:
        k = (lo + hi) / 2
    return k is not None and abs(float(k) / ev - 1) <= BAND


def quotes(series, m):
    ct = int(ts(m["close_time"]))
    p = {"start_ts": ct - 180 * 60, "end_ts": ct, "period_interval": 1}
    d = get(f"{K}/series/{series}/markets/{m['ticker']}/candlesticks", p)
    if d.get("_err"):
        d = get(f"{K}/historical/markets/{m['ticker']}/candlesticks", p)
    rows = []
    for c in d.get("candlesticks") or []:
        rows.append([c.get("end_period_ts"), num(c.get("yes_bid")), num(c.get("yes_ask")),
                     c.get("volume_fp") or c.get("volume")])
    return {"t": m["ticker"], "q": rows, "err": d.get("_err")}


def coinbase(prod, gran, days):
    end, out = int(time.time()), {}
    start = end - days * 86400
    step = 300 * gran
    t = start
    while t < end and time.time() < DEADLINE + 600:
        d = get(f"{CB}/products/{prod}/candles", {"granularity": gran, "start": datetime.fromtimestamp(t, timezone.utc).isoformat(),
                                                    "end": datetime.fromtimestamp(min(t + step, end), timezone.utc).isoformat()})
        if isinstance(d, list):
            for r in d:
                out[r[0]] = r   # [time, low, high, open, close, volume]
        t += step
    rows = sorted(out.values())
    (OUT / f"cb_{prod}_{gran // 60}.json").write_text(json.dumps(rows))
    print("coinbase", prod, gran, len(rows), flush=True)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for prod in ("BTC-USD", "ETH-USD"):
        coinbase(prod, 3600, 3 * 365)
        coinbase(prod, 60, DAYS + 1)
    since = time.time() - DAYS * 86400
    allm = []
    for s in SERIES:
        ms = settled(s, since)
        for m in ms:
            m["_series"] = s
        allm += ms
    with gzip.open(OUT / "markets.jsonl.gz", "wt") as f:
        for m in allm:
            f.write(json.dumps({k: m.get(k) for k in ("ticker", "event_ticker", "_series", "strike_type", "floor_strike",
                                                      "cap_strike", "open_time", "close_time", "result",
                                                      "expiration_value", "volume", "volume_fp", "last_price_dollars")}) + "\n")
    todo = [m for m in allm if keep(m)]
    todo.sort(key=lambda m: m["close_time"], reverse=True)   # newest first so a timeout keeps recent data
    print("markets", len(allm), "to quote", len(todo), flush=True)
    n = 0
    with gzip.open(OUT / "quotes.jsonl.gz", "wt") as f, ThreadPoolExecutor(8) as ex:
        futs = []
        for m in todo:
            futs.append(ex.submit(lambda m=m: quotes(m["_series"], m) if time.time() < DEADLINE else None))
        for fu in futs:
            r = fu.result()
            if r:
                f.write(json.dumps(r) + "\n"); n += 1
                if n % 500 == 0:
                    print("quoted", n, flush=True)
    print("done", n, flush=True)


if __name__ == "__main__":
    sys.exit(main())
