"""One-off data pull for the football-edge research (runs in GitHub Actions; the cloud box can't reach Kalshi/ESPN).

Writes football_data/:
  markets.jsonl.gz  settled Kalshi NFL/CFB game, spread and total markets this season (full market dicts)
  candles.jsonl.gz  per market: hourly yes_bid/yes_ask/price closes for the 4 days before close
  espn_cfb.jsonl.gz ESPN FBS scoreboard rows with the consensus spread/total (NFL lines come from nflverse)
Recommend-only research: public endpoints, no keys."""
from __future__ import annotations

import gzip
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ladder_fetch as lf  # noqa: E402  (shared throttled get, ts, num)

OUT = Path(os.environ.get("OUT", "football_data"))
SINCE = datetime.fromisoformat(os.environ.get("SINCE", "2026-08-20")).replace(tzinfo=timezone.utc).timestamp()
SERIES = os.environ.get("SERIES", "KXNFLGAME,KXNFLSPREAD,KXNFLTOTAL,KXNCAAFGAME,KXNCAAFSPREAD,KXNCAAFTOTAL").split(",")
lf.DEADLINE = time.time() + float(os.environ.get("MINUTES", "50")) * 60
ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/college-football/scoreboard"


def candles(series, m):
    ct = int(lf.ts(m["close_time"]))
    p = {"start_ts": ct - 4 * 86400, "end_ts": ct, "period_interval": 60}
    d = lf.get(f"{lf.K}/series/{series}/markets/{m['ticker']}/candlesticks", p)
    if d.get("_err"):
        d = lf.get(f"{lf.K}/historical/markets/{m['ticker']}/candlesticks", p)
    rows = [[c.get("end_period_ts"), lf.num(c.get("yes_bid")), lf.num(c.get("yes_ask")),
             lf.num(c.get("price")), c.get("volume_fp") or c.get("volume")] for c in d.get("candlesticks") or []]
    return {"t": m["ticker"], "c": rows, "err": d.get("_err")}


def espn_cfb():
    out, d = [], date(2026, 8, 20)
    while d <= date.today():
        j = lf.get(ESPN, {"dates": d.strftime("%Y%m%d"), "groups": 80, "limit": 400})
        for e in j.get("events") or []:
            c = (e.get("competitions") or [{}])[0]
            teams = {t.get("homeAway"): t for t in c.get("competitors") or []}
            o = (c.get("odds") or [{}])[0]
            out.append({"id": e.get("id"), "date": e.get("date"), "neutral": c.get("neutralSite"),
                        "home": (teams.get("home") or {}).get("team", {}).get("abbreviation"),
                        "away": (teams.get("away") or {}).get("team", {}).get("abbreviation"),
                        "home_name": (teams.get("home") or {}).get("team", {}).get("displayName"),
                        "away_name": (teams.get("away") or {}).get("team", {}).get("displayName"),
                        "hs": (teams.get("home") or {}).get("score"), "as": (teams.get("away") or {}).get("score"),
                        "done": (c.get("status") or {}).get("type", {}).get("completed"),
                        "details": o.get("details"), "spread": o.get("spread"), "total": o.get("overUnder"),
                        "ml_home": (o.get("homeTeamOdds") or {}).get("moneyLine"),
                        "ml_away": (o.get("awayTeamOdds") or {}).get("moneyLine")})
        d += timedelta(days=1)
    with gzip.open(OUT / "espn_cfb.jsonl.gz", "wt") as f:
        f.writelines(json.dumps(r) + "\n" for r in out)
    print("espn cfb", len(out), flush=True)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    espn_cfb()
    allm = []
    for s in SERIES:
        for m in lf.settled(s, SINCE):
            m["_series"] = s
            allm.append(m)
    with gzip.open(OUT / "markets.jsonl.gz", "wt") as f:
        f.writelines(json.dumps(m) + "\n" for m in allm)
    # NFL first (smaller, Carson's main interest), then CFB; newest first inside each so a timeout keeps recent weeks.
    allm.sort(key=lambda m: (not m["_series"].startswith("KXNFL"), -(lf.ts(m["close_time"]) or 0)))
    print("markets", len(allm), flush=True)
    n = 0
    with gzip.open(OUT / "candles.jsonl.gz", "wt") as f, ThreadPoolExecutor(8) as ex:
        for r in ex.map(lambda m: candles(m["_series"], m) if time.time() < lf.DEADLINE else None, allm):
            if r:
                f.write(json.dumps(r) + "\n"); n += 1
                if n % 1000 == 0:
                    print("candles", n, flush=True)
    print("done", n, flush=True)


if __name__ == "__main__":
    sys.exit(main())
