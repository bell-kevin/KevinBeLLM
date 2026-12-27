import asyncio, json, sys, time
sys.path.insert(0, sys.argv[1])
import httpx
from pathlib import Path
from app.config import load_settings
from app.tools import ToolRunner, ToolError
calls = json.loads(Path(sys.argv[2]).read_text())
out = open(sys.argv[3], "w")
async def main():
    settings = load_settings()
    async with httpx.AsyncClient(trust_env=False) as client:
        for number, (zone, name, args) in enumerate(calls, 1):
            runner = ToolRunner(client, settings, zone)
            start = time.time()
            try:
                r = await runner.run(name, args)
                text, sources = r.content, r.sources
            except ToolError as exc:
                text, sources = "TOOL ERROR: " + str(exc), ()
            print(f"### {number}. {name} {json.dumps(args)} [{zone}] {time.time()-start:.1f}s {len(text)} chars\n{text}\nSOURCES {json.dumps(sources)}\n", file=out, flush=True)
            await asyncio.sleep(0.5)
asyncio.run(main())
