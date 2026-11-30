"""Leak-free NFL forecast test with a "time portal". Recommend-only research; places no orders.

Default source is the FREE portal (kil_capital/research/free_portal.py: official injury report, GDELT news
headlines, Wayback Machine page text, all held to the cutoff). SOURCE=epochal uses Epochal's paid Time Portal.

Question: does an LLM that reads what was on the web 6 hours before kickoff (injury news, previews)
forecast 2026 NFL games better than Vegas and Kalshi, and would that have produced bets at Kalshi's
real price after fees?

Leak controls
  * Every Epochal search is held to as_of = kickoff - H hours, so no page published later is seen.
  * The forecasting model's training cutoff must precede the games (the portal cannot hide what the
    weights remember). Only 2026 regular-season games are used; set FORECAST_MODEL to a model whose
    cutoff is before Sept 2026.
  * The model sees no scores, no results and no market prices. A no-dossier forecast from the same
    model is kept too, so we can tell the value of the news from the value of the model alone.

Stages (each reads/writes OUT dir, resumable, skips games already done)
  dossier   (free, or EPOCHAL_API_KEY with SOURCE=epochal)  what could be read before as_of
  coverage  (no keys)            how many games got usable pre-kickoff material (writes COVERAGE.md)
  export    (no keys)            blind pack (no scores, no prices) for a forecaster with no API bill
  import    (no keys)            read forecasts.csv (game_id,p_home,p_bare) back in
  forecast  ANTHROPIC_API_KEY    optional paid route: 2 model calls per game
  score     (no keys)            Brier / log loss vs Vegas de-vig and Kalshi mid, then bets at ask+fee

usage: python -m kil_capital.research.epochal_nfl <stage> <nflverse games.csv> [football_data dir]
env: OUT (default epochal_data), H (hours before kickoff, default 6), MAX_GAMES, MAX_REQUESTS (default 90),
     FORECAST_MODEL (default claude-opus-5-5), WEEKS (e.g. "1-12")
"""
import csv, gzip, json, math, os, re, sys, time, collections
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

OUT = Path(os.environ.get("OUT", "epochal_data"))
H = float(os.environ.get("H", "6"))
TEAM = {"ARI": "Arizona Cardinals", "ATL": "Atlanta Falcons", "BAL": "Baltimore Ravens", "BUF": "Buffalo Bills",
        "CAR": "Carolina Panthers", "CHI": "Chicago Bears", "CIN": "Cincinnati Bengals", "CLE": "Cleveland Browns",
        "DAL": "Dallas Cowboys", "DEN": "Denver Broncos", "DET": "Detroit Lions", "GB": "Green Bay Packers",
        "HOU": "Houston Texans", "IND": "Indianapolis Colts", "JAX": "Jacksonville Jaguars", "KC": "Kansas City Chiefs",
        "LA": "Los Angeles Rams", "LAC": "Los Angeles Chargers", "LV": "Las Vegas Raiders", "MIA": "Miami Dolphins",
        "MIN": "Minnesota Vikings", "NE": "New England Patriots", "NO": "New Orleans Saints", "NYG": "New York Giants",
        "NYJ": "New York Jets", "PHI": "Philadelphia Eagles", "PIT": "Pittsburgh Steelers", "SEA": "Seattle Seahawks",
        "SF": "San Francisco 49ers", "TB": "Tampa Bay Buccaneers", "TEN": "Tennessee Titans", "WAS": "Washington Commanders"}
# Sites whose pages are mostly odds/picks: excluded so the dossier is news, not the market itself.
ODDS_SITES = ["covers.com", "actionnetwork.com", "oddsshark.com", "vegasinsider.com", "draftkings.com",
              "fanduel.com", "betmgm.com", "caesars.com", "kalshi.com", "polymarket.com", "sportsline.com",
              "pickswise.com", "oddstrader.com", "bettingpros.com"]
MAX_TEXT = 3500  # characters of page text kept per result


def games(path):
    lo, hi = (int(x) for x in os.environ.get("WEEKS", "1-18").split("-"))
    out = []
    for r in csv.DictReader(open(path)):
        if r["season"] != "2026" or r["game_type"] != "REG" or not r["gametime"]: continue
        if not lo <= int(r["week"]) <= hi: continue
        ko = datetime.fromisoformat(f"{r['gameday']}T{r['gametime']}").replace(tzinfo=ZoneInfo("America/New_York"))
        if ko > datetime.now(timezone.utc) - timedelta(hours=12): continue  # only finished games
        out.append(dict(r, ko=ko, as_of=(ko - timedelta(hours=H)).astimezone(timezone.utc)))
    out.sort(key=lambda g: g["ko"])
    n = int(os.environ.get("MAX_GAMES", "0") or 0)
    if n:  # spread a small pilot across the season rather than taking week 1 only
        step = max(1, len(out) // n); out = out[::step][:n]
    return out


def load(name):
    p = OUT / name
    return {json.loads(l)["game_id"]: json.loads(l) for l in open(p)} if p.exists() else {}


def append(name, row):
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / name, "a") as f: f.write(json.dumps(row, default=str) + "\n")


# ---------------------------------------------------------------- stage 1: dossiers from the Time Portal
def dossier(gs):
    if os.environ.get("SOURCE", "free") == "epochal": return dossier_epochal(gs)
    from kil_capital.research.free_portal import Portal
    done = load("dossiers.jsonl"); P = Portal(2026); t_end = time.time() + 60 * float(os.environ.get("MINUTES", "80"))
    for g in gs:
        if g["game_id"] in done: continue
        if time.time() > t_end: print("time budget reached"); break
        a, h = TEAM[g["away_team"]], TEAM[g["home_team"]]
        inj = {g["away_team"]: P.injuries(g["away_team"], g["week"]), g["home_team"]: P.injuries(g["home_team"], g["week"])}
        heads = []
        for q in (f'"{h.split()[-1]}" "{a.split()[-1]}" NFL', f'"{h}" injury', f'"{a}" injury'):
            heads += P.headlines(q, g["as_of"])
        seen = set(); heads = [x for x in heads if not (x["url"] in seen or seen.add(x["url"]))][:30]
        pages = []
        for x in heads:
            if len(pages) >= 4: break
            pg = P.page(x["url"], g["as_of"])
            if pg: pages.append(dict(pg, title=x["title"], seen=x["seen"]))
        append("dossiers.jsonl", dict(game_id=g["game_id"], as_of=g["as_of"], away=g["away_team"], home=g["home_team"],
                                      week=g["week"], source="free", injuries=inj, headlines=heads, pages=pages,
                                      hits=[dict(title=p_["title"], url=p_["url"], domain="", published_at=p_["captured"], text=p_["text"]) for p_ in pages]))
        print(g["game_id"], "inj", sum(map(len, inj.values())), "heads", len(heads), "pages", len(pages), dict(P.calls))


def coverage(gs):
    dos = load("dossiers.jsonl"); n = len(gs); rows = [dos[g["game_id"]] for g in gs if g["game_id"] in dos]
    c = lambda f: sum(1 for d in rows if f(d))
    L = [f"# Free time portal coverage, 2026 NFL (cutoff = kickoff - {H:g}h)\n",
         f"{len(rows)} of {n} finished games have a dossier.\n",
         "| what the dossier has | games | share |", "|---|---|---|"]
    for name, f in (("official injury report entries", lambda d: any(d.get("injuries", {}).values())),
                    ("at least 1 news headline seen before cutoff", lambda d: d.get("headlines")),
                    ("at least 3 headlines", lambda d: len(d.get("headlines", [])) >= 3),
                    ("at least 1 full article archived before cutoff", lambda d: d.get("pages")),
                    ("at least 2 full articles", lambda d: len(d.get("pages", [])) >= 2),
                    ("nothing at all", lambda d: not (any(d.get("injuries", {}).values()) or d.get("headlines")))):
        k = c(f); L.append(f"| {name} | {k} | {k / max(1, len(rows)) * 100:.0f}% |")
    L.append("\nGames counted as usable for the test: those with at least 1 headline or 1 full article.")
    OUT.mkdir(parents=True, exist_ok=True); (OUT / "COVERAGE.md").write_text("\n".join(L) + "\n"); print("\n".join(L))


def export(gs):
    """Blind pack: matchup, cutoff, injuries, headlines, article text. No scores, no lines, no prices."""
    dos = load("dossiers.jsonl"); out = []
    for g in gs:
        d = dos.get(g["game_id"])
        if not d: continue
        inj = "\n".join(f"  {t}: " + ("; ".join(v) if v else "none listed") for t, v in d.get("injuries", {}).items())
        heads = "\n".join(f"  - {x['title']} ({x['domain']}, seen {x['seen'][:16]})" for x in d.get("headlines", [])[:12])
        pages = "\n".join(f"  [{p['captured'][:8]}] {p['title']}: {p['text']}" for p in d.get("pages", []))
        out.append(f"## {g['game_id']} | {TEAM[g['away_team']]} at {TEAM[g['home_team']]} | wk {g['week']} | cutoff {g['as_of']:%Y-%m-%d %H:%M} UTC\n"
                   f"Injury report (Out/Doubtful/Questionable):\n{inj}\nHeadlines:\n{heads or '  none'}\nArticles:\n{pages or '  none'}\n")
    OUT.mkdir(parents=True, exist_ok=True); (OUT / "BLIND_PACK.md").write_text("\n".join(out)); print(len(out), "games exported")


def import_forecasts(gs):
    p = OUT / "forecasts.csv"; done = load("forecasts.jsonl"); n = 0
    for r in csv.DictReader(open(p)):
        if r["game_id"] in done: continue
        append("forecasts.jsonl", dict(game_id=r["game_id"], model=r.get("model", "claude-session"), p_news=float(r["p_home"]),
                                       p_bare=float(r["p_bare"]) if r.get("p_bare") else None, pages=None))
        n += 1
    print(n, "forecasts imported")


def dossier_epochal(gs):
    from epochal.api import Client
    from epochal.api._errors import APIError
    done, used, cap = load("dossiers.jsonl"), 0, int(os.environ.get("MAX_REQUESTS", "90"))
    with Client() as client:
        for g in gs:
            if g["game_id"] in done: continue
            if used + 2 > cap: print(f"request cap {cap} reached"); break
            a, h = TEAM[g["away_team"]], TEAM[g["home_team"]]
            portal = client.time_portal(g["as_of"])
            queries = [f"{a} vs {h} injury report week {g['week']}", f"{a} at {h} preview week {g['week']} 2026"]
            hits, leaks = [], 0
            try:
                for q in queries:
                    res = portal.search(q, num_results=5, include_text=True, exclude_domains=ODDS_SITES,
                                        published_after=g["as_of"] - timedelta(days=8))
                    used += 1
                    for x in res.results:
                        if x.published_at and x.published_at > g["as_of"]: leaks += 1; continue  # belt and braces
                        hits.append(dict(q=q, title=x.title, url=x.url, domain=x.domain,
                                         published_at=x.published_at, text=(x.text or x.snippet or "")[:MAX_TEXT]))
            except APIError as e:
                print("stop:", e.status, e.kind, e); break
            seen = set(); hits = [x for x in hits if not (x["url"] in seen or seen.add(x["url"]))]
            append("dossiers.jsonl", dict(game_id=g["game_id"], as_of=g["as_of"], away=g["away_team"],
                                          home=g["home_team"], week=g["week"], hits=hits, leaks=leaks))
            print(g["game_id"], len(hits), "pages", "leaks dropped", leaks, "requests", used)
    print("requests used", used)


# ---------------------------------------------------------------- stage 2: model forecasts
PROMPT = """You are forecasting an NFL game. It is {when} ({hours:g} hours before kickoff).
Game: {away} at {home}, 2026 regular season week {week}.
{body}
Give the probability that the HOME team ({home}) wins. Do not use any market odds; reason from team
quality, injuries, rest, travel and the news above. Reply with one JSON object only:
{{"p_home": <number between 0.02 and 0.98>, "reasons": "<one sentence>"}}"""


def ask(model, text):
    import httpx
    for i in range(5):
        r = httpx.post("https://api.anthropic.com/v1/messages", timeout=120, headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
            json=dict(model=model, max_tokens=400, messages=[{"role": "user", "content": text}]))
        if r.status_code in (429, 500, 502, 503, 529): time.sleep(2 ** i * 5); continue
        r.raise_for_status()
        out = "".join(b.get("text", "") for b in r.json()["content"])
        m = re.search(r"\{.*\}", out, re.S)
        p = float(json.loads(m.group(0))["p_home"]) if m else None
        return min(0.98, max(0.02, p)) if p is not None else None, out
    raise RuntimeError("model API kept failing")


def forecast(gs):
    model = os.environ.get("FORECAST_MODEL", "claude-opus-5-5")
    dos, done = load("dossiers.jsonl"), load("forecasts.jsonl")
    for g in gs:
        d = dos.get(g["game_id"])
        if not d or g["game_id"] in done: continue
        args = dict(when=g["as_of"].strftime("%Y-%m-%d %H:%M UTC"), hours=H, away=TEAM[g["away_team"]],
                    home=TEAM[g["home_team"]], week=g["week"])
        news = "\n\n".join(f"[{x['published_at'] or 'undated'}] {x['title']} ({x['domain']})\n{x['text']}"
                           for x in d["hits"]) or "(no pages found)"
        p_news, why_news = ask(model, PROMPT.format(body="News and reports published before now:\n\n" + news, **args))
        p_bare, why_bare = ask(model, PROMPT.format(body="(No news provided; use what you know.)", **args))
        append("forecasts.jsonl", dict(game_id=g["game_id"], model=model, p_news=p_news, p_bare=p_bare,
                                       pages=len(d["hits"]), why_news=why_news[-300:], why_bare=why_bare[-300:]))
        print(g["game_id"], p_bare, "->", p_news)


# ---------------------------------------------------------------- stage 3: scoring and bets
fee = lambda p, C=10: math.ceil(0.07 * C * p * (1 - p) * 100 - 1e-9) / 100 / C  # Kalshi taker fee / contract
imp = lambda o: 100 / (o + 100) if o > 0 else -o / (-o + 100)
FIX = {"JAC": "JAX", "LAR": "LA", "WSH": "WAS"}


def kalshi_home(fd, gs):
    """Kalshi KXNFLGAME home-YES bid/ask at kickoff - H, from the football-data branch files."""
    if not fd or not Path(fd, "markets.jsonl.gz").exists(): return {}
    C = {}
    for l in gzip.open(f"{fd}/candles.jsonl.gz", "rt"):
        c = json.loads(l); C[c["t"]] = c["c"]
    by_key = {(g["gameday"], g["away_team"], g["home_team"]): g for g in gs}
    out = {}
    for l in gzip.open(f"{fd}/markets.jsonl.gz", "rt"):
        m = json.loads(l)
        if m["_series"] != "KXNFLGAME": continue
        ev = m["event_ticker"].split("-")[1]; d = datetime.strptime(ev[:7], "%y%b%d").date(); t = ev[7:]
        for g in gs:
            if abs((g["ko"].date() - d).days) > 1: continue
            for i in range(2, 5):
                if (FIX.get(t[:i], t[:i]), FIX.get(t[i:], t[i:])) != (g["away_team"], g["home_team"]): continue
                if not m["ticker"].split("-")[-1].startswith(t[i:]): continue  # home-YES contract only
                t0 = g["as_of"].timestamp()
                snap = [c for c in C.get(m["ticker"], []) if c[0] and c[0] <= t0 and c[1] is not None and c[2] is not None]
                if snap and 0 < snap[-1][1] <= snap[-1][2] < 1: out[g["game_id"]] = (snap[-1][1], snap[-1][2])
    return out


def score(gs, fd):
    fc = load("forecasts.jsonl"); K = kalshi_home(fd, gs); rows = []
    for g in gs:
        f = fc.get(g["game_id"])
        if not f or f["p_news"] is None or not g["home_score"]: continue
        y = int(g["home_score"]) > int(g["away_score"])
        if g["home_score"] == g["away_score"]: continue
        ph = imp(int(g["home_moneyline"])); pa = imp(int(g["away_moneyline"]))
        r = dict(gid=g["game_id"], wk=int(g["week"]), y=y, news=f["p_news"], bare=f["p_bare"], vegas=ph / (ph + pa))
        if g["game_id"] in K: b, a = K[g["game_id"]]; r.update(kalshi=(a + b) / 2, bid=b, ask=a)
        rows.append(r)
    L = []
    def line(s): print(s); L.append(s)
    ll = lambda p, y: -math.log(p if y else 1 - p)
    line(f"# Time portal NFL test, source {os.environ.get('SOURCE', 'free')} (as_of = kickoff - {H:g}h)\n")
    line(f"{len(rows)} graded games, {sum('kalshi' in r for r in rows)} with a Kalshi price. Lower is better.\n")
    line("| forecaster | games | Brier | log loss |\n|---|---|---|---|")
    for k in ("vegas", "kalshi", "bare", "news"):  # bare may be missing on imported forecasts
        rs = [r for r in rows if r.get(k) is not None]
        if rs: line(f"| {k} | {len(rs)} | {sum((r[k]-r['y'])**2 for r in rs)/len(rs):.4f} | {sum(ll(r[k], r['y']) for r in rs)/len(rs):.4f} |")
    # paired test: news vs vegas log loss per game
    d = [ll(r["news"], r["y"]) - ll(r["vegas"], r["y"]) for r in rows]
    if len(d) > 2:
        m = sum(d) / len(d); sd = (sum((x - m) ** 2 for x in d) / (len(d) - 1)) ** .5
        line(f"\nnews minus Vegas log loss: {m:+.4f} per game, z = {m / (sd / len(d) ** .5 if sd else 1):+.2f} (negative = news model better)")
    line("\n## Bets: buy the side the news model rates above Kalshi ask + fee + margin\n")
    line("| margin | bets | won | P&L per contract | ROI |\n|---|---|---|---|---|")
    for mg in (0.0, 0.03, 0.05, 0.08):
        pnl = cost = n = w = 0
        for r in rows:
            if "ask" not in r: continue
            for p, c, win in ((r["news"], r["ask"], r["y"]), (1 - r["news"], 1 - r["bid"], not r["y"])):
                if p > c + fee(c) + mg:
                    n += 1; w += win; cost += c + fee(c); pnl += win - c - fee(c)
        line(f"| {mg:.2f} | {n} | {w} | {pnl:+.2f} | {pnl / cost * 100 if cost else 0:+.1f}% |")
    OUT.mkdir(parents=True, exist_ok=True); (OUT / "REPORT.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    stage, gpath = sys.argv[1], sys.argv[2]
    gs = games(gpath)
    print(len(gs), "games in scope")
    {"dossier": lambda: dossier(gs), "forecast": lambda: forecast(gs), "coverage": lambda: coverage(gs),
     "export": lambda: export(gs), "import": lambda: import_forecasts(gs),
     "score": lambda: score(gs, sys.argv[3] if len(sys.argv) > 3 else None)}[stage]()
