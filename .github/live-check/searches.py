import asyncio, json, sys, time
sys.path.insert(0, sys.argv[1])
import httpx
from app import tools
from app.config import load_settings
from app.searches import Searches
tools.USER_AGENT = "assistant-tools/2.0 (+https://example.org/contact)"
async def main():
    desk = Searches()
    async with httpx.AsyncClient(trust_env=False) as client:
        for name, query in [("web_search", "college football bowl games today December 26 2026"), ("web_search", "College football bowl games today  December 26 2026"), ("web_search", "how to unclog a sink"), ("news_search", "winter storm")]:
            runner = tools.ToolRunner(client, load_settings(), "America/Denver", searches=desk); start = time.time()
            try: data = json.loads((await runner.run(name, {"query": query})).content)
            except tools.ToolError as exc: print("FAILED", query, exc, flush=True); continue
            print(f"{name} {query!r} [{time.time()-start:.1f}s] results={len(data['results'])} note={data.get('note')!r} silent={data.get('engines_without_an_answer')!r}")
            sys.stdout.flush()
asyncio.run(main())
