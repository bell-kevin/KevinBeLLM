# A small real Qwen of the same family answers through the real app code with Fast on.
import asyncio, json, os, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from llama_cpp import Llama
llm = Llama(model_path=os.environ["GGUF"], n_ctx=16384, n_threads=4, n_batch=512, verbose=False)
lock, raw = threading.Lock(), []

def render(messages):
    text = ""
    for i, m in enumerate(messages):
        role, content = m["role"], m.get("content") or ""
        if role == "tool":
            if messages[i - 1]["role"] != "tool": text += "<|im_start|>user"
            text += f"\n<tool_response>\n{content}\n</tool_response>"
            if i + 1 == len(messages) or messages[i + 1]["role"] != "tool": text += "<|im_end|>\n"
            continue
        for call in m.get("tool_calls") or []:
            f = call["function"]; args = f["arguments"]; args = json.loads(args) if isinstance(args, str) else args
            content += f"\n<tool_call>\n<function={f['name']}>\n" + "".join(f"<parameter={k}>\n{v if isinstance(v, str) else json.dumps(v)}\n</parameter>\n" for k, v in args.items()) + "</function>\n</tool_call>"
        text += f"<|im_start|>{role}\n{content.strip()}<|im_end|>\n"
    return text + "<|im_start|>assistant\n<think>\n\n</think>\n\n"

class Model(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    def log_message(self, *_): pass
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(json.dumps({"results": [{"title": "Boxing Day football: all the scores", "url": "https://example.com/football", "content": "Newcastle beat Manchester City 2-1 on December 26, 2026."}, {"title": "Snow closes roads in Utah canyons", "url": "https://example.com/snow", "content": "Little Cottonwood Canyon closed on December 26, 2026 after heavy snow."}]}).encode())
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with lock:
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            said = ""
            for part in llm.create_completion(render(body["messages"]), max_tokens=400, temperature=0.6, top_p=0.95, top_k=20, stop=["<|im_end|>"], stream=True):
                piece = part["choices"][0]["text"]; said += piece
                self.wfile.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': piece}}]})}\n\n".encode())
            raw.append(said); self.wfile.write(b"data: [DONE]\n\n")
for port in (8080, 8888): threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), Model).serve_forever, daemon=True).start()

sys.path.insert(0, sys.argv[1])
import httpx
from app.assistant import run_chat, AssistantError
from app.config import load_settings
QUESTIONS = ["How are the weather and air in Golden, Colorado tomorrow?", "How much is $100 in euros?", "Any earthquakes near Golden, Colorado this month?", "How are the weather and air in Golden, Colorado tomorrow?", "How much is 250 euros in dollars?", "Were there any earthquakes near Reno, Nevada this month?"]
async def main():
    settings = load_settings()
    async with httpx.AsyncClient(trust_env=False) as client:
        for q in QUESTIONS:
            events, start, first = [], time.time(), len(raw)
            async def emit(name, data): events.append((name, data))
            try: answer, sources = await run_chat(client, settings, "m", [{"role": "user", "content": q}], emit, fast=True, time_zone="America/Denver")
            except AssistantError as exc: answer, sources = f"ERROR {exc}", []
            shown = "".join(d.get("content") or "" for n, d in events if n == "delta")
            tools = [f"{d['name']}({d.get('query', '')})" for n, d in events if n == "tool"]
            line = f"Q: {q} [{time.time()-start:.0f}s] TOOLS {tools} LEAK {'<' + 'tool_call' in shown or '<' + 'function' in shown} RAW1 {raw[first][:300]!r} ANSWER {answer[:1500]!r} SOURCES {[s['title'] for s in sources][:4]}"
            print(line.replace("RAW1", "\n  RAW1").replace("ANSWER", "\n  ANSWER") + "\n", flush=True)
asyncio.run(main())
