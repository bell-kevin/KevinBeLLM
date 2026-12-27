# The real sources through the app's own tool, cut down to what is needed to judge them.
import asyncio, json, sys, time
sys.path.insert(0, "services/assistant-web")
import httpx
from app import tools
tools.USER_AGENT = "assistant-tools/2.0 (+https://example.org/contact)"
from app.config import load_settings
from app.tools import ToolRunner, ToolError
S = "sports_scores"
CALLS = [
 (S, {"league": "college_football", "day": "today"}), (S, {"league": "college_football", "team": "Miami"}), (S, {"league": "college_football", "team": "Weber State"}), (S, {"league": "college_football", "team": "Utah"}), (S, {"league": "college_football", "team": "Texas Tech"}), (S, {"league": "college_football", "day": "2026-12-19"}), (S, {"league": "college_football", "day": "2026-12-31"}), (S, {"league": "college_football", "team": "Ohio State"}),
 (S, {"league": "nba", "day": "Christmas Eve"}),
]
async def main():
    settings = load_settings()
    async with httpx.AsyncClient(trust_env=False, headers={"User-Agent": tools.USER_AGENT}) as client:
        for name, args in CALLS:
            start = time.time()
            try:
                r = await ToolRunner(client, settings, "America/Denver").run(name, args); d = json.loads(r.content)
            except ToolError as exc:
                print(f"## {args} {time.time()-start:.1f}s REFUSED {exc}", flush=True); continue
            games = d.get("games", [])
            print(f"## {args} {time.time()-start:.1f}s {len(r.content)} chars, {len(games)} games, team {d.get('team')}, updated {d.get('source_updated')}, now {d.get('now')}, note {d.get('note')}" if name == S else f"## {args} {json.dumps(d.get('converted'))}", flush=True)
            for g in games[:6]: print("   ", " ; ".join(f"{v}" for k, v in g.items()))
            for k in ("last_games_before", "next_games_after"):
                if d.get(k): print("   ", k, len(d[k]), " ; ".join(f"{v}" for v in d[k][0].values()))
asyncio.run(main())
