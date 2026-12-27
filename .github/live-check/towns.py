# A small real Qwen of the same family is asked about towns without a state, many times over.
# Only its first lookup is read, and the place that the real place search then settles on.
import asyncio, json, os, random, re, sys, threading, time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from llama_cpp import Llama
THINK, FULL = os.environ["MODE"] == "think", os.environ.get("FULL") == "1"
sys.path.insert(0, sys.argv[1])
import small_render
from app.tool_text import tools_prompt
llm = Llama(model_path=os.environ["GGUF"], n_ctx=40960 if os.environ.get("BOWL") else 16384, n_threads=4, n_batch=512, verbose=False)
lock = threading.Lock()
start_state = {}
def prepare(prompt):
    """The tools and the rules are the same each time, so they are read once."""
    head = prompt.split("<|im_start|>user", 1)[0]
    if head not in start_state:
        llm.reset(); llm.eval(llm.tokenize(head.encode(), add_bos=False, special=True)); start_state.clear(); start_state[head] = llm.save_state()
    llm.load_state(start_state[head])

class Model(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    def log_message(self, *_): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = body["messages"]
        if body.get("tools"):
            messages = [{"role": "system", "content": f"{tools_prompt(body['tools'])}\n\n{messages[0]['content']}"}, *messages[1:]]
        with lock:
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            thinking, held = THINK, ""
            stop = ["<|im_end|>"] if FULL else ["<|im_end|>", "</tool_call>"]
            try:
                prompt = small_render.render(messages, THINK); prepare(prompt)
                for part in llm.create_completion(llm.tokenize(prompt.encode(), add_bos=False, special=True), max_tokens=int(os.environ.get('LONG', '700')), seed=random.randrange(2**31), temperature=0.6, top_p=0.95, top_k=20, stop=stop, stream=True):
                    piece = part["choices"][0]["text"]
                    if thinking:
                        held += piece
                        if "</think>" not in held: continue
                        thought, piece = held.split("</think>", 1); thinking = False
                        self.wfile.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'reasoning_content': thought}}]})}\n\n".encode())
                    if piece: self.wfile.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': piece}}]})}\n\n".encode())
                if not FULL: self.wfile.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': '</tool_call>'}}]})}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
            except OSError: pass
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8080), Model).serve_forever, daemon=True).start()

import httpx
from app import assistant, tools
tools.USER_AGENT = "assistant-tools/2.0 (+https://example.org/contact)"
from app.config import load_settings
ASK = ["How are the weather and air in {} tomorrow?", "What is the weather in {}?", "How are the weather and air in {} tomorrow?", "Any earthquakes near {} this month?", "What time is it in {}?"]
WITHOUT = ["Lafayette", "Englewood", "Westminster", "Brighton", "Lakewood", "Aurora", "Farmington", "Clinton"]
NAMED = ["Aurora, Illinois", "Lafayette IN", "Englewood, New Jersey", "brighton england", "Westminster in California", "Lakewood OH"]
async def main():
    settings, limit, start = load_settings(), float(os.environ.get("LIMIT", "600")), time.time()
    seen, cache = Counter(), {}
    async with httpx.AsyncClient(trust_env=False) as client:
        real, first = assistant.ToolRunner.run, {}
        async def run(self, name, arguments):
            if FULL: 
                t0 = time.time(); result = await real(self, name, arguments); data = json.loads(result.content); print("   CALL", name, arguments, f"{time.time()-t0:.1f}s, nitrogen {'nitrogen' in result.content.lower()}", "->", len(result.content), "characters,", len(data.get("results") or []), "results, place", (data.get("location") or data.get("there") or {}).get("resolved_name") or (data.get("there") or {}).get("place"), flush=True); return result
            place = arguments.get("location") or arguments.get("place") if isinstance(arguments, dict) else None
            where = "-"
            if place:
                try: where = json.loads((await real(self, "date_time", {"place": place})).content)["there"]["place"]
                except Exception as exc: where = f"failed: {str(exc)[:90]}"
            first.setdefault("call", (name, place, where)); first.setdefault("args", arguments); first["task"].cancel()
            await asyncio.sleep(5)
        assistant.ToolRunner.run = run
        if os.environ.get("REFUSED"):
            # What his server met: every engine turned it away.
            from app.searches import Found
            async def refuse(self, query, *rest, news):
                return Found(failed={"brave.news": "too many requests", "duckduckgo news": "CAPTCHA", "google news": "CAPTCHA"} if news else {"brave": "too many requests", "duckduckgo": "CAPTCHA"})
            assistant.ToolRunner._ask_engines = refuse
        def talk(question):
            if not isinstance(question, tuple): return [{"role": "user", "content": question}]
            return [{"role": "user", "content": "How does a refrigerator keep food cold?"}, {"role": "assistant", "content": "It moves heat. A compressor squeezes a refrigerant, which gives its heat off at the back, then expands and takes heat up inside, so the food cools ([Refrigerator](https://en.wikipedia.org/wiki/Refrigerator))."}, {"role": "user", "content": question[0]}]
        if os.environ.get("VARIANT") == "m":
            assistant._LOOK_BEFORE_EXPLAINING = "(Note from the app, not from the user: if answering this means explaining how something works or why it happens, and the article about it was not read earlier in this conversation, call wikipedia for that article first, whatever you already know. If not, answer as usual. Do not mention this note.)"
        listed = []
        async def one(question):
            first.clear()
            began = time.time(); first["words"] = None
            async def emit(name, data):
                if name == "delta" and first["words"] is None and str(data.get("content", "")).strip(): first["words"] = time.time() - began
            first["task"] = asyncio.create_task(assistant.run_chat(client, settings, "m", talk(question), emit, reasoning=THINK, fast=not THINK, time_zone="America/Denver"))
            listed.clear()
            try: answer, sources = await first["task"]; listed.extend(s['title'] for s in sources)
            except asyncio.CancelledError: answer = None
            except assistant.AssistantError as exc: answer = f"ERROR {exc}"
            return first.get("call"), answer
        if os.environ.get("QUESTIONS"):
            asked = {
                "explain": ["How does a refrigerator keep food cold?", "What causes the tides?", "Explain how a car engine works, step by step, in detail.", "How does Wi-Fi work?"],
                "chat": ["Write a two-line birthday wish for a colleague.", "Guitar or piano for a beginner? Just give me your opinion.", "Give me five name ideas for a gray cat.", "Write a Python function that reverses a string."],
                "bowl": ["Search the web: which college football bowl games are on today?", "Which college football bowl games are on today and what time do they start?", "Search the web: which college football bowl games are on today?"],
                "times": ["What time is it in Tokyo?", "A meeting is at 3 PM in London on January 12. What time is that for me?", "What time is 7:30 PM Eastern for me?", "The webinar starts at noon Pacific. When is that here?", "What time does the Super Bowl start this season, and where is it?", "What time is it in Paris right now?"],
                "scoresa": ["Who won last night's NBA games?", "How did the Utah Jazz do in their last game?", "What were the NHL scores last night?", "What was the score of the Utah football team's last game, and when do they play next?"],
                "scoresb": ["Is an NBA game on right now, and what's the score?", "Were there any NBA games on Christmas Eve?", "Who won last night's NFL games?", "Who won the Pinstripe Bowl today?", "What were last night's scores?"],
            }[os.environ["QUESTIONS"]]
            for q in asked:
                start = time.time(); _call, answer = await one(q); print(f"Q {q} (first words after {first.get('words') or 0:.0f}s, all after {time.time()-start:.0f}s)\n  A {' '.join((answer or '').split())[:1500]}\n  LISTED {listed}\n", flush=True)
            return
        if FULL:
            others = ["Search the web: when is the next Super Bowl and where is it played?", "Search the web: who won the 2026 World Series?", "Search the web: when does the 2027 Sundance Film Festival start and where is it?"]
            bowl = "Search the web: which college football bowl games are on today?"
            for q in ([bowl, others[0 if THINK else 2], "How are the weather and air in Aurora tomorrow?", bowl] if os.environ.get("REFUSED") else [bowl] * 2) if os.environ.get("BOWL") else ["How are the weather and air in Lafayette tomorrow?", "Any earthquakes near Lafayette this month?", "What time is it in Englewood?", "What is the weather in Aurora, Illinois?", "How are the weather and air in Lafayette tomorrow?"]:
                _call, answer = await one(q); print(f"Q {q}\n  A {' '.join((answer or '').split())[:1100]}\n  LISTED {listed}\n", flush=True)
            return
        if os.environ.get("CALLS"):
            asked = {"explain": ["Explain how a car engine works, step by step, in detail.", "How does a refrigerator keep food cold?", "Why is the sky blue?", "How do vaccines work?", "Explain how a mortgage works.", "What causes the tides?", "Walk me through how a bill becomes a law in the US.", "How does Wi-Fi work?", "Can you explain photosynthesis in simple words?"],
                "chat": ["Hi, how are you?", "Write a two-line birthday wish for a colleague.", "Guitar or piano for a beginner? Just give me your opinion.", "Write a Python function that reverses a string.", "Give me five name ideas for a gray cat.", "Explain what this code does: print(sum(i * i for i in range(4)))", "Make this friendlier: Send me the report today.", "Thanks, that helped!", "Write a short poem about snow.", "How do I politely turn down a dinner invitation?", "What should I cook tonight with eggs and rice?", "How are you able to answer me without the internet?"],
                "follow": [("Thanks, that helped!",), ("Can you say that in one sentence?",), ("Which brand would you buy? Just your opinion.",), ("And how does a freezer stay colder than that?",), ("Turn that into a short poem.",), ("Can you explain that to a five year old?",), ("Why does that matter for food safety?",)],
                "other": ["How are the weather and air in Aurora tomorrow?", "When does the Jazz game start tonight?", "The webinar starts at noon Pacific. When is that here?", "Search the web: which college football bowl games are on today?", "Who wrote the book Dune?", "What's in the news today?", "How tall is Mount Everest?", "Who won last night's NBA games?"]}[os.environ["CALLS"]]
            while time.time() - start < limit:
                for q in asked:
                    if time.time() - start > limit: break
                    call, answer = await one(q)
                    seen[(q, call[0] if call else "NO LOOKUP", json.dumps(first.get("args"))[:90] if call else "")] += 1
            for (q, name, args), count in sorted(seen.items(), key=str): print(f"{count:3} {q} -> {name} {args}")
            return
        turn = 0
        while time.time() - start < limit:
            for town in (WITHOUT if turn % 3 else NAMED):
                if time.time() - start > limit: break
                question = ASK[(turn + len(town)) % 5].format(town)
                call, answer = await one(question)
                seen[(town, *(call or ("no lookup", "asked which one" if re.search(r"which|specif|clarif", answer or "") else "answered by itself", "")))] += 1
            turn += 1
    for (town, name, place, where), count in sorted(seen.items(), key=str): print(f"{count:3} {town!r}: {name}({place!r}) -> {where}")
asyncio.run(main())
