# Where the right article stands in Wikipedia's own search, for the wordings a model uses. Figures only.
import json, re, sys, time, urllib.parse, urllib.request
UA = {"User-Agent": "assistant-tools/2.0 (+https://example.org/contact)"}
BOWL = r"^2026.27 NCAA football bowl games$"
CASES = [(q, BOWL) for q in ["college football bowl games December 26 2026", "college football bowl games today December 26, 2026", "college football bowl schedule December 26 2026 TV times channels", "2026-27 college football bowl schedule", "which college football bowl games are on today Saturday December 26 2026", "site:espn.com college football bowl schedule December 26 2026", "\"December 26, 2026\" college football bowl games", "ESPN college football bowl schedule 2026-2027 December 26", "NCAA football bowl games December 26 2026 kickoff times matchups", "bowl games today", "college bowl games Saturday Dec 26 2026 TV schedule ESPN ABC kickoff"]] + [
 ("SpaceX Starship latest launch date result", r"Starship"), ("2028 presidential election candidates announced so far", r"2028 .*(presidential election|primaries)"),
 ("Utah Jazz score last night", r"2026.27 Utah Jazz season"), ("Utah Jazz record this season 2026-27 standings", r"2026.27 Utah Jazz season"), ("NFL games today December 26 2026", r"2026 NFL season"),
 ("when is the Super Bowl 2027 date and location", r"Super Bowl LXI$"), ("next Super Bowl date and location", r"Super Bowl LXI$"), ("next Super Bowl date and location 2026 2027", r"Super Bowl LXI$"), ("Super Bowl 2027", r"Super Bowl LXI$"), ("upcoming SpaceX launches schedule", r"SpaceX|Falcon|Starship"), ("when does daylight saving time start 2027", r"(?i)daylight saving"), ("Sundance Film Festival 2027 dates location", r"2027 Sundance"), ("2027 Sundance Film Festival start date location", r"2027 Sundance"), ("when does the 2027 Sundance Film Festival start and where is it", r"2027 Sundance"), ("Winter Olympics 2034 Utah venues", r"2034 Winter Olympics"), ("Utah Legislature 2027 session start date", r"Utah.*(Legislature|legislative)"), ("Academy Awards 2027 date host", r"99th Academy Awards"), ("winter storm December 2026 snowfall", r"2026.27 (North American winter|.*winter)"),
 ("iPhone 18 release date and price", r"iPhone 18"), ("Utah minimum wage 2027", r"(?i)minimum wage"), ("who won the World Series 2026", r"2026 World Series"), ("latest Ubuntu release version December 2026", r"Ubuntu"),
 ("FIFA World Cup 2026 winner final score", r"2026 FIFA World Cup"), ("Python 3.15 release date new features", r"Python"), ("current population of Clearfield Utah", r"Clearfield, Utah"), ("how to unclog a kitchen sink", r"(?i)drain|plunger|sink")]
sys.path.insert(0, "services/live-tools")
from app.lookups import key_words as short
def get(**p):
    p |= {"format": "json", "formatversion": 2}
    for n in range(3):
        try: return json.load(urllib.request.urlopen(urllib.request.Request("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(p), headers=UA), timeout=20))
        except Exception as exc: err = exc; time.sleep(3)
    return {"error": str(err)}
def search(q): return [r["title"] for r in get(action="query", list="search", srsearch=q, srlimit=8).get("query", {}).get("search", [])]
def rank(titles, want): return next((n for n, t in enumerate(titles, 1) if re.search(want, t)), None)
def shown(b, a, want):
    from itertools import zip_longest
    order = list(dict.fromkeys(t for pair in zip_longest(b, a) for t in pair if t)); n = rank(order, want); return n if n and n <= 3 else "no"
for q, want in CASES:
    a, b = search(q), search(short(q))
    print(f"{q!r}: whole {rank(a, want)} of {len(a)}, short {rank(b, want)} of {len(b)}, shown {shown(b, a, want)}  ({short(q)})", flush=True); time.sleep(0.5)
