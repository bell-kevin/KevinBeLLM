# Does SearXNG leave out the engines it is told to leave alone? Figures only.
import json, sys, time, urllib.parse, urllib.request
from collections import Counter
def ask(q, **more):
    url = "http://127.0.0.1:8888/search?" + urllib.parse.urlencode({"q": q, "format": "json", "language": "en-US", "safesearch": 1, **more})
    data = json.load(urllib.request.urlopen(urllib.request.Request(url, headers={"X-Real-IP": "127.0.0.1"}), timeout=30))
    by = Counter(engine for item in data["results"] for engine in item.get("engines", []))
    return f"{len(data['results'])} results {dict(by)} silent {data.get('unresponsive_engines')}"
print("news, nothing left out:", ask("winter storm", categories="news")); time.sleep(3)
print("news, one left out:", ask("college football", categories="news", disabled_engines="google news__news")); time.sleep(3)
print("news, all left out:", ask("utah snow", categories="news", disabled_engines="brave.news__news,duckduckgo news__news,google news__news")); time.sleep(3)
print("web, nothing left out:", ask("bowl games")); time.sleep(3)
print("web, two left out:", ask("Ubuntu", disabled_engines="brave__general,duckduckgo__general"))
