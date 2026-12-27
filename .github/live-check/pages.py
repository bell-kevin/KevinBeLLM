# Opens real pages with the app's own code and says what a model would get to read of them.
import asyncio, json, sys, time
sys.path.insert(0, sys.argv[1])
import httpx
from app import tools
from app.config import load_settings
tools.USER_AGENT = "assistant-tools/2.0 (+https://example.org/contact)"
BOWLS = ["Pinstripe", "Fenway", "Mayo", "68 Ventures", "Cactus"]
PAGES = [
 ("https://sports.yahoo.com/college-football/articles/college-football-bowl-games-2026-064444751.html", BOWLS),
 ("https://finchannel.com/college-football-bowl-games-today-virginia-chases-a-record-minnesota-defends-a-streak/146198/sport/2026/12/", BOWLS),
 ("https://www.popticular.com/2026-12-26/college-bowl-games-today-dec-26-tv-channels/53610/", BOWLS),
 ("https://www.news-journalonline.com/story/sports/college/ucf/2026-12-26/ucf-minnesota-tv-channel-football-bowl-game-schedule-today/93381051007/", BOWLS),
 ("https://www.usatoday.com/story/sports/college/ucf/2026-12-06/ucf-minnesota-bowl-game-schedule-cactus/93112848007/", BOWLS),
 ("https://www.cbssports.com/betting/news/how-where-to-bet-on-2026-cfb-bowl-games-betting-apps-almost-4k-in-sportsbook-promos-for-december-26/", BOWLS),
 ("https://www.msn.com/en-us/news/other/how-to-watch-pittsburgh-vs-james-madison-2026-fenway-bowl/ar-AA2knvkB", BOWLS),
 ("https://el-balad.com/17079516", BOWLS),
 ("https://www.fbschedules.com/ncaa/college-football-bowl-schedule.php", BOWLS), ("https://fbschedules.com/college-football-bowl-schedule/", BOWLS),
 ("https://www.ncaa.com/news/football/article/2026-12-23/2026-27-college-football-bowl-game-schedule-scores-tv-channels-times", BOWLS),
 ("https://www.espn.com/college-football/story/_/id/48958840/2026-college-football-playoff-bowl-schedule-46-games", BOWLS),
 ("https://www.nbcsports.com/college-football/news/what-college-football-bowl-games-are-on-today-friday-dec-26-full-schedule-tv-kickoff-times-central-michigan-northwestern-new-mexico-fiu-utsa", ["kickoff", "GameAbove"]),
 ("https://www.si.com/fannation/college/cfb-hq/schedules/2026-27-ncaa-college-football-bowl-schedule-tv-channels-scores-kickoff-times", BOWLS),
 ("https://fansided.com/ncaaf/college-football-bowl-games-on-today-schedule-results-and-chaos-meter-01kc2gdenx8v", ["Bowl"]),
 ("https://www.cbssports.com/college-football/news/college-football-bowl-schedule-scores-2025-26/", ["Pinstripe", "Fenway"]),
 ("https://ca.sports.yahoo.com/news/bowl-game-schedule-today-breaking-100558183.html", ["Bowl"]),
 ("https://www.aol.com/articles/bowl-game-schedule-today-previewing-110512340.html", ["Bowl"]),
 ("https://opb.org/article/2026/12/24/the-weather-outside-is-frightful-christmas-eve-travelers-face-delayed-flights-and-flooded-roads", ["flight"]),
 ("https://www.ksl.com/article/51654327/the-weather-outside-is-frightful-christmas-eve-travelers-face-delayed-flights-and-flooded-roads", ["flight"]),
 ("https://www.cbsnews.com/news/winter-storm-forecast-ice-snow-northeast-great-lakes", ["storm"]),
 ("https://www.yahoo.com/news/articles/winter-storms-cancel-least-1-231009991.html", ["flight"]),
 ("https://www.adn.com/nation-world/2026/12/24/the-weather-outside-is-frightful-christmas-eve-travelers-face-delayed-flights-and-flooded-roads/", ["flight"]),
 ("https://www.landofbasketball.com/nba_daily_summary/20261226.htm", ["Points"]),
 ("https://www.basketball-reference.com/leagues/NBA_2026_games-december.html", ["Boston"]),
 ("https://www.nba.com/news/starting-5-dec-27-2025", ["points"]),
 ("https://www.espn.com/nba/schedule", ["Lakers"]), ("https://en.wikipedia.org/wiki/2026%E2%80%9327_NCAA_football_bowl_games", BOWLS),
 ("https://www.bbc.com/news", ["news"]), ("https://apnews.com/", ["news"]), ("https://www.npr.org/", ["news"]), ("https://www.weather.gov/", ["Weather"]),
 ("https://docs.python.org/3/library/html.parser.html", ["HTMLParser"]), ("https://example.com/", ["domain"]),
]
async def main():
    settings = load_settings()
    for url, words in PAGES:
        start = time.time()
        try:
            result = await tools.safe_fetch_page(None, url, settings.fetch_max_bytes, settings.tool_result_max_chars, settings.fetch_deadline_seconds)
            raw = json.loads(result.content); text = raw.get("content") or raw.get("data_excerpt") or ""
            print(f"OK   {url.split('/')[2]} [{time.time()-start:.1f}s] chars={len(text)} rendered={len(result.content)} cut={raw.get('truncated')} note={'note' in raw} words={ {w: text.count(w) for w in words} }", flush=True)
        except tools.ToolError as exc: print(f"FAIL {url.split('/')[2]} [{time.time()-start:.1f}s] {str(exc)[:80]}", flush=True)
asyncio.run(main())
