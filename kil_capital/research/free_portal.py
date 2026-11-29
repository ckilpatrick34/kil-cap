"""Free "time portal": what could be read about an NFL game before a cutoff, using only free sources.

A do-it-yourself stand-in for Epochal's Time Portal. It is thinner and patchier than Epochal, and says so:
every dossier records which sources answered and which came back empty.

Sources, each held to the cutoff `as_of`:
  1. Official NFL injury report (nflverse injuries_<season>.csv). Game statuses (Out / Doubtful /
     Questionable) are published before kickoff, so they are leak-free by construction.
  2. GDELT DOC 2.0 news search: articles GDELT first *saw* between as_of - 7 days and as_of. The
     timestamp is GDELT's crawl time, not the publisher's claimed date, so a later-edited page cannot
     sneak in. Headlines only from this step.
  3. Internet Archive Wayback Machine: full text of those articles from the last capture taken at or
     before as_of (CDX API with to=as_of). No capture before as_of -> the article is not read at all;
     the live page is never fetched, because it may have been edited after the game.

What this cannot do that Epochal claims to: no general web search index frozen in time (GDELT covers
news only, and only a rolling ~3 months), and many articles have no Wayback capture before kickoff.
Network: web.archive.org and api.gdeltproject.org are blocked from the Claude cloud container, so this
runs in GitHub Actions.
"""
import csv, io, json, re, time, html
from datetime import timedelta, timezone
import httpx

UA = {"User-Agent": "kil-cap-research/0.1 (historical backtest)"}
ODDS_SITES = ("covers.com", "actionnetwork.com", "oddsshark.com", "vegasinsider.com", "draftkings.com",
              "fanduel.com", "betmgm.com", "caesars.com", "kalshi.com", "polymarket.com", "sportsline.com",
              "pickswise.com", "oddstrader.com", "bettingpros.com", "sportsbookreview.com", "dimers.com",
              "oddschecker.com", "bleacherreport.com/betting")
KEEP = re.compile(r"injur|questionable|doubtful|\bout\b|ruled out|inactive|start|quarterback|\bQB\b|weather|"
                  r"wind|suspend|return|practice|limited|depth|preview|matchup|rest", re.I)


class Portal:
    def __init__(self, season, pause=1.0):
        self.c = httpx.Client(timeout=40, headers=UA, follow_redirects=True)
        self.pause, self.calls = pause, collections_counter()
        self.inj = self._injuries(season)

    # ---- 1. official injury report
    def _injuries(self, season):
        url = f"https://github.com/nflverse/nflverse-data/releases/download/injuries/injuries_{season}.csv"
        try:
            r = self.c.get(url); r.raise_for_status()
        except httpx.HTTPError as e:
            print("injury report unavailable:", e); return {}
        out = {}
        for x in csv.DictReader(io.StringIO(r.text)):
            if x["report_status"] in ("Out", "Doubtful", "Questionable"):
                out.setdefault((x["team"], int(x["week"])), []).append(
                    f"{x['position']} {x['full_name']}: {x['report_status']} ({x['report_primary_injury'] or 'n/a'})")
        return out

    def injuries(self, team, week):
        return self.inj.get((team, int(week)), [])

    # ---- 2. GDELT headlines seen before as_of
    def headlines(self, query, as_of, days=7, n=25):
        q = {"query": f"{query} sourcelang:english", "mode": "artlist", "format": "json", "maxrecords": n,
             "sort": "datedesc", "startdatetime": (as_of - timedelta(days=days)).strftime("%Y%m%d%H%M%S"),
             "enddatetime": as_of.strftime("%Y%m%d%H%M%S")}
        js = self._get_json("https://api.gdeltproject.org/api/v2/doc/doc", q, "gdelt")
        out = []
        for a in (js or {}).get("articles", []):
            seen = _gdelt_time(a.get("seendate", ""))
            if not seen or seen > as_of: continue  # belt and braces
            if any(s in a.get("url", "") for s in ODDS_SITES): continue
            out.append(dict(title=a.get("title", ""), url=a["url"], domain=a.get("domain", ""), seen=seen.isoformat()))
        return out

    # ---- 3. Wayback text as captured at or before as_of
    def page(self, url, as_of, max_chars=1500):
        ts = as_of.strftime("%Y%m%d%H%M%S")
        js = self._get_json("https://web.archive.org/cdx/search/cdx",
                            {"url": url, "output": "json", "to": ts, "limit": "-1",
                             "filter": "statuscode:200", "fl": "timestamp,original"}, "cdx")
        if not js or len(js) < 2: return None
        cap_ts, orig = js[-1]
        if cap_ts > ts: return None
        try:
            r = self.c.get(f"https://web.archive.org/web/{cap_ts}id_/{orig}"); self.calls["wayback"] += 1
            time.sleep(self.pause)
            if r.status_code != 200: return None
        except httpx.HTTPError:
            return None
        text = _text(r.text)
        keep = [s for s in re.split(r"(?<=[.!?])\s+", text) if KEEP.search(s)]
        return dict(url=orig, captured=cap_ts, text=" ".join(keep)[:max_chars] or text[:max_chars])

    def _get_json(self, url, params, tag):
        for i in range(4):
            try:
                r = self.c.get(url, params=params); self.calls[tag] += 1
                time.sleep(self.pause * (6 if tag == "gdelt" else 1))  # GDELT asks for ~1 request / 5 s
                if r.status_code == 429 or r.status_code >= 500: time.sleep(10 * (i + 1)); continue
                if r.status_code != 200: return None
                return r.json() if r.text.strip() else None
            except (httpx.HTTPError, json.JSONDecodeError):
                time.sleep(5 * (i + 1))
        self.calls[tag + "_fail"] += 1
        return None


def collections_counter():
    import collections
    return collections.Counter()


def _gdelt_time(s):
    from datetime import datetime
    try: return datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError: return None


def _text(h):
    h = re.sub(r"(?is)<(script|style|noscript|nav|footer|header|aside)\b.*?</\1>", " ", h)
    h = re.sub(r"(?s)<[^>]+>", " ", h)
    return re.sub(r"\s+", " ", html.unescape(h)).strip()
