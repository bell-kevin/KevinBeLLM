// The real page, the real app and the real live-tools service, with a scripted model.
import http from "node:http"; import fs from "node:fs"; import path from "node:path"; import { spawn } from "node:child_process";
import { chromium } from "playwright-core";
const { APP_DIR, OUT, DATA_DIR } = process.env;
const BASE = "http://127.0.0.1:3000", EMAIL = "sample.person@example.com", PASSWORD = "a-made-up-test-password";
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
const results = [];
const check = (name, ok, detail = "") => { results.push(`${ok ? "PASS" : "FAIL"} ${name}${detail ? " : " + detail : ""}`); console.log(results.at(-1)); };


const call = (name, args) => ({ name, args });
const asText = ({ name, args }) => `<tool_call>\n<function=${name}>\n${Object.entries(args).map(([k, v]) => `<parameter=${k}>\n${v}\n</parameter>`).join("\n")}\n</function>\n</tool_call>`;
const site = (n) => ["https://example.com", "https://example.org", "https://example.net", "https://www.example.com"][n % 4];
const TV = Array.from({ length: 7 }, (_, n) => ({ title: `Morning show at ${n + 5} o'clock`, url: `${site(n)}/tv/${n}`, content: "Headlines and weather." }));
const STORIES = [
  { title: "Snow closes two passes in the Rockies", url: "https://example.org/weather/passes?ref=feed", content: "Crews expect to reopen both passes on Sunday." },
  { title: "City library stays open late this winter", url: "https://example.com/city/library", content: "All branches stay open until nine." },
  { title: "Local team wins its tenth game in a row", url: "https://example.net/sports/tenth-win", content: "The streak is the longest in the club's history." },
  { title: "New train line opens between two cities", url: "https://www.example.com/travel/train", content: "The first train left at six this morning." },
];
const NEWS = `Here is what is in the news today:

- **Snow:** Two mountain passes in the Rockies are closed. Crews expect to reopen both on Sunday ([Example Weather](https://example.org/weather/passes)).
- **Library:** Every branch of the city library stays open until nine this winter ([Example City](https://example.com/city/library)).
- **Sports:** The local team won its tenth game in a row, the longest streak in the history of the club ([Example Sports](https://example.net/sports/tenth-win)).
- **Travel:** A new train line opened this morning, and the first train left at six ([Example Travel](https://www.example.com/travel/train)).

These come from short news summaries, not from the full articles. Want me to open one of them?`;
const SCRIPT = [
  [/news today/, [() => call("news_search", { query: "tv" }), () => call("news_search", { query: "stories" }), () => NEWS]],
  [/Civil War end/, [() => call("wikipedia", { topic: "American Civil War" }), () => call("wikipedia", { topic: "Battle of Appomattox Court House" }), () => "The American Civil War ended in the spring of 1865. Robert E. Lee surrendered to Ulysses S. Grant at Appomattox Court House on April 9, 1865, and the last Confederate forces gave up over the next weeks."]],
  [/weather in Golden/, [() => call("get_weather", { location: "Golden, Colorado" }), () => "It is clear and cold in Golden right now."]],
  [/fails/, [null]],
  [/breaks halfway/, [() => Array.from({ length: 24 }, (_, n) => `Paragraph ${n + 1} of an answer that never gets to its end.`).join("\n\n") + "\u0000"]],
  [/two dates/, [() => "**23,957 days** passed between the two events (about 65 years, 7 months, 3 days).\n\nHere is the weekday of each one. The first flight was in the winter, in the dunes of North Carolina, and the landing was in the summer, a quarter of a million miles away.\n\n- **Wright brothers' first flight:** December 17, 1903, a **Thursday**\n- **Apollo 11 Moon landing:** July 20, 1969, a **Sunday**"]],
  [/long one/, [() => Array.from({ length: 24 }, (_, n) => `Paragraph ${n + 1} of a long answer, which goes on for a while so that it wraps.`).join("\n\n")]],
];
let slow = 4; const requests = [];
http.createServer(async (req, res) => {
  if (req.url === "/v1/models") { res.writeHead(200, { "Content-Type": "application/json" }); return res.end(JSON.stringify({ data: [{ id: "kevinbellm-27b", meta: { parameter_size: "27.3B", quantization_level: "Q5_K - Small", size: 18.2e9 } }] })); }
  let body = ""; for await (const part of req) body += part;
  const asked = JSON.parse(body); requests.push(asked);
  const users = asked.messages.map((m, i) => [m, i]).filter(([m]) => m.role === "user" && !m.content.startsWith("The tools are now unavailable"));
  const [question, at] = users.at(-1), rounds = asked.messages.slice(at).filter((m) => m.role === "assistant").length;
  const [, steps] = SCRIPT.find(([pattern]) => pattern.test(question.content));
  if (steps[0] === null) { res.writeHead(500); return res.end("{}"); }
  const said = steps[Math.min(rounds, steps.length - 1)]();
  res.writeHead(200, { "Content-Type": "text/event-stream" });
  const text = typeof said === "string" ? said : asText(said);
  for (let i = 0; i < text.length; i += 6) { res.write(`data: ${JSON.stringify({ choices: [{ index: 0, delta: { content: text.slice(i, i + 6) } }] })}\n\n`); await sleep(slow); if (text.endsWith("\u0000") && i > text.length / 2) return res.destroy(); }
  res.write("data: [DONE]\n\n"); res.end();
}).listen(8080, "127.0.0.1");
http.createServer((req, res) => { const q = new URL(req.url, "http://x").searchParams.get("q"); res.writeHead(200, { "Content-Type": "application/json" }); res.end(JSON.stringify({ results: q === "tv" ? TV : [...TV.map((r) => ({ ...r, url: r.url + "b" })).slice(0, 4), ...STORIES] })); }).listen(8888, "127.0.0.1");

const env = { ...process.env, PUBLIC_URL: BASE, DEFAULT_MODEL: "kevinbellm-27b", ADMIN_EMAIL: EMAIL, ADMIN_NAME: "KevinBeLLM Admin", ADMIN_PASSWORD: PASSWORD, DATA_DIR };
const log = fs.createWriteStream(path.join(OUT, `app-log-${process.env.THINKS}.txt`));
await new Promise((ok) => spawn("python", ["-m", "app.bootstrap"], { cwd: APP_DIR, env, stdio: "inherit" }).on("exit", ok));
const app = spawn("python", [process.env.SERVE_APP, APP_DIR], { cwd: APP_DIR, env });
app.stdout.pipe(log); app.stderr.pipe(log);
for (let i = 0; i < 80; i += 1) { try { if ((await fetch(`${BASE}/health`)).ok) break; } catch {} await sleep(150); }

// Android's text size setting multiplies every font size and leaves the rest alone.
const zoomCss = (css, zoom) => `${css.replace(/font-size:\s*([^;]+);/g, (all, v) => (/^[\d.]+em$/.test(v.trim()) ? all : `font-size: calc((${v}) * ${zoom});`))}\nbody { font-size: calc(16px * ${zoom}); font-family: Roboto, sans-serif; }\n`;
const browser = await chromium.launch({ channel: "chrome", args: ["--font-render-hinting=none"] });
const context = await browser.newContext({ viewport: { width: 427, height: 795 }, deviceScaleFactor: 2.25, isMobile: true, hasTouch: true, colorScheme: "light", reducedMotion: "reduce", timezoneId: "America/Denver" });
let page = await context.newPage(); page.setDefaultTimeout(15000);
const css = fs.readFileSync(path.join(APP_DIR, "static/styles.css"), "utf8");
await page.route("**/styles.css*", (route) => route.fulfill({ contentType: "text/css", body: zoomCss(css, 1.56) }));
await page.goto(`${BASE}/login.html`);
await page.fill("#email", EMAIL); await page.fill("#password", PASSWORD); await page.click("#loginSubmit");
await page.waitForFunction(() => document.getElementById("modelSelect")?.value === "kevinbellm-27b");

const choose = (mode) => page.tap(`.mode-option:has(input[value="${mode}"])`);
const picture = async (name) => { await page.evaluate(() => { document.activeElement?.blur(); }); await sleep(120); await page.screenshot({ path: path.join(OUT, name), animations: "disabled" }); };
const newChat = () => page.evaluate(() => { document.getElementById("newChatButton").click(); });
const announced = () => page.waitForFunction(() => /complete|failed/.test(document.getElementById("streamAnnouncement").textContent) && document.getElementById("stopButton").hidden !== false, null, { timeout: 40000 });
// Where the last visible line of the conversation ends, and where its window and the box begin.
const where = () => page.evaluate(() => {
  const body = document.querySelector(".message:last-child .message-body"); const last = [...body.querySelectorAll("*")].filter((e) => e.getClientRects().length).reduce((low, e) => Math.max(low, e.getBoundingClientRect().bottom), 0);
  const scroll = document.getElementById("chatScroll"), box = document.getElementById("composerForm").getBoundingClientRect();
  return { gap: Math.round(box.top - last), hidden: Math.round(last - scroll.getBoundingClientRect().bottom), toEnd: Math.round(scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight), top: scroll.scrollTop, box: Math.round(box.height), wide: document.documentElement.scrollWidth - innerWidth };
});
const settle = () => page.evaluate(() => new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(ok, 60)))));
const toEnd = async () => { await page.evaluate(() => document.getElementById("chatScroll").scrollTo(0, 1e6)); await settle(); };
const draft = async (text) => { await page.fill("#promptInput", text); await settle(); };
const small = (w) => w.gap >= 14 && w.gap <= 45 && w.hidden <= 0 && w.wide <= 0;
const show = (w) => JSON.stringify(w);
// The start of the last answer: 0 when it is at the top of the conversation.
const startAt = () => page.evaluate(() => Math.round(document.querySelector(".message-assistant:last-child").getBoundingClientRect().top - document.getElementById("chatScroll").getBoundingClientRect().top));
const typing = () => page.evaluate(() => document.activeElement === document.getElementById("promptInput"));
async function send(text, same = false, key = false) {
  await page.evaluate((same) => { if (!same) document.getElementById("newChatButton").click(); document.getElementById("streamAnnouncement").textContent = "";
    window.behind = []; const frame = window.realFrame ||= window.requestAnimationFrame.bind(window);
    window.requestAnimationFrame = (then) => frame((at) => { then(at); const t = document.querySelector(".message-assistant:last-child .message-text"); const s = document.getElementById("chatScroll");
      if (t && t.textContent && document.getElementById("stopButton").hidden === false) { const range = document.createRange(); range.selectNodeContents(t); const rects = range.getClientRects(); const low = rects.length ? rects[rects.length - 1].bottom : 0; const box = s.getBoundingClientRect(); window.behind.push([Math.round(low - box.bottom), Math.round(t.closest(".message").getBoundingClientRect().top - box.top)]); } }); }, same);
  if (key) { await page.tap("#promptInput"); await page.fill("#promptInput", text); await page.keyboard.press("Enter"); } else { await page.fill("#promptInput", text); await page.tap("#sendButton"); }
  await page.waitForFunction(() => document.querySelector(".message-assistant:last-child")); await sleep(150);
}
async function ask(text, same = false, key = false) { await send(text, same, key); return answer(); }
async function answer() {
  await announced(); await settle();
  return { text: await page.textContent(".message-assistant:last-child"), sources: await page.$$eval(".message-assistant:last-child .source-link span:first-child", (all) => all.map((e) => e.textContent)), looks: await page.evaluate(() => window.behind || []), after: await where(), start: await startAt(), typing: await typing() };
}
await picture("start-think.png"); await choose("fast");
let r = await ask("What changed in the news today?");
check("news lists only the four stories it linked", JSON.stringify(r.sources) === JSON.stringify(STORIES.map((s) => s.title)), r.sources.join(" | "));
// In each frame either the last line is above the box, or the answer has reached the top and stays there.
const followed = (looks) => looks.length > 20 && looks.every(([low, top]) => top >= -1 && (low <= 0 || top <= 1)) && looks.at(-1)[1] <= 1;
check("phone: New shows once there is a conversation, with room for the model", await page.isVisible("#headerNewChat") && (await page.evaluate(() => { const m = document.querySelector(".model-control").getBoundingClientRect(), n = document.getElementById("headerNewChat").getBoundingClientRect(), meta = document.getElementById("modelMeta"); return m.right <= n.left && meta.getClientRects().length === 1 && document.getElementById("modelOnlyName").scrollWidth <= m.width + 1 && n.height >= 44; })));
check("the page followed the news until its start was at the top", followed(r.looks), `${r.looks.length} looks, last ${r.looks.at(-1)}`);
check("a finished answer shows its start", Math.abs(r.start) <= 1 && r.after.toEnd > 100, `start ${r.start} ${show(r.after)}`); check("and the keyboard stays closed", !r.typing);
await picture("finished-phone.png");
await page.setViewportSize({ width: 427, height: 430 }); await settle(); await sleep(100); check("the keyboard opening leaves the start in view", Math.abs(await startAt()) <= 1, `${await startAt()}`);
await page.setViewportSize({ width: 427, height: 795 }); await settle(); await sleep(100); check("and closing it again too", Math.abs(await startAt()) <= 1, `${await startAt()}`);
await page.setViewportSize({ width: 868, height: 354 }); await settle(); await sleep(150); check("turning the phone keeps the start", Math.abs(await startAt()) <= 1, `${await startAt()}`); await picture("finished-sideways.png");
await page.setViewportSize({ width: 427, height: 795 }); await settle(); await sleep(150); check("and turning it back", Math.abs(await startAt()) <= 1, `${await startAt()}`);
r = await ask("What changed in the news today?", true, true); check("a second answer, sent with the keyboard's key, shows its start", Math.abs(r.start) <= 1 && followed(r.looks) && !r.typing, `start ${r.start} typing ${r.typing}`);
// One tap for a new conversation, and Undo.
{ await page.evaluate(() => document.getElementById("chatScroll").scrollTo(0, 333)); await settle(); await page.fill("#promptInput", "half a thought"); await page.tap("#headerNewChat"); await settle();
  check("one tap starts over", await page.isVisible("#emptyState") && !(await page.isVisible("#messages")) && !(await page.isVisible("#headerNewChat")) && (await page.inputValue("#promptInput")) === "" && !(await typing())); await picture("new-conversation-undo.png");
  check("the start page still fits above the box with Undo there", await page.evaluate(() => { const s = document.getElementById("chatScroll"); return s.scrollHeight <= s.clientHeight + 1; }), await page.evaluate(() => { const s = document.getElementById("chatScroll"); return `${s.scrollHeight} ${s.clientHeight}`; }));
  await page.tap("#undoButton"); await settle(); check("Undo brings back both answers, the place and the draft", (await page.$$(".message-assistant")).length === 2 && (await where()).top === 333 && (await page.inputValue("#promptInput")) === "half a thought" && !(await page.isVisible("#undoNotice")), `${(await where()).top}`);
  await page.fill("#promptInput", ""); const n0 = requests.length; r = await ask("What changed in the news today?", true); check("and the conversation goes on with what was said before", r.sources.length === 4 && requests[n0].messages.filter((m) => m.role === "user").length === 3, `${requests[n0].messages.map((m) => m.role).join()}`);
  slow = 14; await send("A long one please"); await sleep(1500); await page.tap("#headerNewChat"); await sleep(1500); check("a tap while an answer is written starts over at once", await page.isVisible("#emptyState") && await page.isVisible("#sendButton")); const n1 = requests.length; await page.tap("#undoButton"); r = await answer(); check("Undo gets that answer back whole, without asking again", /Paragraph 24/.test(r.text) && requests.length === n1 && Math.abs(r.start) <= 1, `${r.start} ${requests.length - n1}`);
  await send("A long one please"); await sleep(800); await page.tap("#headerNewChat"); slow = 4; await page.fill("#promptInput", "Just two dates"); await page.tap("#sendButton"); await sleep(150); r = await answer(); check("the next question ends the offer and gets its answer", /23,957/.test(r.text) && !(await page.isVisible("#undoNotice")) && (await page.$$(".message-assistant")).length === 1);
  await page.reload(); await page.waitForFunction(() => document.getElementById("modelSelect")?.value === "kevinbellm-27b"); await sleep(400); check("a reload brings back nothing that was set aside", await page.isVisible("#emptyState")); await choose("fast");
  r = await ask("What changed in the news today?"); await page.tap("#headerNewChat"); await newChat(); await settle(); check("a second New keeps Undo", await page.isVisible("#undoNotice")); await page.tap("#undoButton"); await settle(); check("and it still works", (await page.$$(".message-assistant")).length === 1); }
const cdp = await context.newCDPSession(page); const swipe = async (y) => { const from = y < 0 ? 600 : 200, at = (y) => ({ touchPoints: [{ x: 210, y }] }); const top = (await where()).top; await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", ...at(from) }); for (let i = 1; i <= 12; i += 1) { await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", ...at(from + (y * i) / 12) }); await sleep(16); } await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] }); console.log(`swipe ${y}: ${top} to ${(await where()).top}`); };
slow = 14; await send("A long one please"); await page.waitForFunction(() => document.getElementById("chatScroll").scrollHeight > 2200, null, { timeout: 30000 }); await swipe(-400); await sleep(600); let mine = (await where()).top; r = await answer(); check("someone who scrolls on while it is written stays there", mine > 300 && Math.abs(r.after.top - mine) <= 1, `${mine} ${r.after.top}`);
await send("A long one please"); await page.waitForFunction(() => document.getElementById("chatScroll").scrollHeight > 2200, null, { timeout: 30000 }); await swipe(100); await sleep(600); mine = (await where()).top; r = await answer(); check("and so does someone who scrolls up", r.start > 24 && Math.abs(r.after.top - mine) <= 1, `${mine} ${r.after.top}`);
await send("A long one please"); await page.waitForFunction(() => document.getElementById("chatScroll").scrollHeight > 1600); await swipe(-22); r = await answer(); check("a brush of the page changes nothing", Math.abs(r.start) <= 1, `${r.start}`);
await send("A long one please"); await sleep(1500); await page.tap("#promptInput"); r = await answer(); check("typing the next question meanwhile keeps the keyboard", r.typing && Math.abs(r.start) <= 1, `${r.start}`);
await send("A long one please"); await sleep(1200); await page.reload(); await page.waitForFunction(() => document.querySelector(".message-assistant")); await page.waitForFunction(() => document.getElementById("chatScroll").scrollHeight > 2600 && document.getElementById("stopButton").hidden, null, { timeout: 40000 }); await settle(); check("after a reload the answer shows its start too", Math.abs(await startAt()) <= 1, `${await startAt()}`); await choose("fast");
await send("A long one please"); await page.waitForFunction(() => document.getElementById("chatScroll").scrollHeight > 2200, null, { timeout: 30000 }); await page.tap("#stopButton"); await settle(); await sleep(300); check("Stop leaves the page where it is", Math.abs(await startAt()) <= 1 && !(await typing()), `${await startAt()}`);
slow = 4; r = await ask("This one breaks halfway"); check("a failure partway shows Try again", await page.isVisible(".message-retry") && r.after.toEnd <= 1 && r.after.hidden <= 0, show(r.after));
await page.evaluate(() => document.getElementById("newChatButton").click()); await settle(); check("a new conversation leaves the keyboard closed", !(await typing()));
await page.tap('.suggestion-grid button:has-text("Learn")'); check("a starter question fills the box, with Send ready and no keyboard", !(await typing()) && (await page.inputValue("#promptInput")).length > 10 && await page.isEnabled("#sendButton"));
r = await ask("What changed in the news today?");
await toEnd(); let w = await where(); check("phone: small space under the last source", small(w), show(w)); await picture("end-phone.png");
const LONG = "This is a longer question that needs a few lines in the box, because it says a lot about what I want to know and why I want to know it, and then goes on a little more.";
await draft(LONG); w = await where(); check("phone: a longer draft moves the last source up with it", small(w) && w.box > 180, show(w)); await picture("end-phone-draft.png");
await draft(""); w = await where(); check("phone: and back when the draft is gone", small(w) && w.toEnd <= 1, show(w));
await page.evaluate(() => document.getElementById("chatScroll").scrollTo(0, 60)); await settle(); const before = await where(); await draft(LONG); w = await where(); check("reading higher up: a draft moves nothing", before.top === w.top && before.top === 60, `${before.top} ${w.top}`); await draft("");
await toEnd(); await page.setViewportSize({ width: 427, height: 430 }); await settle(); await sleep(100); w = await where(); check("phone with its keyboard open: the end stays in view", small(w), show(w)); await picture("end-keyboard.png");
await page.setViewportSize({ width: 427, height: 795 }); await settle(); await sleep(100); w = await where(); check("phone with its keyboard closed again", small(w) && w.toEnd <= 1, show(w));
await page.setViewportSize({ width: 868, height: 354 }); await settle(); await sleep(150); w = await where(); check("sideways: the end stays in view", small(w), show(w)); await picture("end-sideways.png");
await draft(LONG + " " + LONG); w = await where(); check("sideways with a longer draft", small(w), show(w)); await draft("");
await page.setViewportSize({ width: 427, height: 795 }); await settle(); await sleep(150); w = await where(); check("upright again: the end stays in view", small(w), show(w));
r = await ask("When did the Civil War end?"); check("an answer without links names its two articles", r.sources.length === 2 && r.sources.every((s) => s.startsWith("Wikipedia: ")), r.sources.join(" | ")); await toEnd(); await picture("end-civil-war.png"); w = await where(); check("short answer: small space or none needed", w.hidden <= 0, show(w));
r = await ask("What is the weather in Golden?"); check("the weather names its forecast only", r.sources.length === 1 && /Weather for Golden/.test(r.sources[0]), r.sources.join(" | "));
r = await ask("Just two dates"); await toEnd(); w = await where(); check("phone: small space under an answer that ends in text", small(w), show(w)); await picture("end-text.png");
r = await ask("A long one please"); check("a long answer is followed the same way", followed(r.looks) && Math.abs(r.start) <= 1, `${r.looks.length} looks, start ${r.start}`); check("no sources without a lookup", r.sources.length === 0);
await sleep(61000); r = await ask("This one fails"); await page.evaluate(() => document.getElementById("newChatButton").click()); await settle(); await page.tap("#undoButton"); await settle(); check("Undo keeps Try again", await page.isVisible(".message-retry")); w = await where(); check("Try again is above the box", await page.isVisible(".message-retry") && w.hidden <= 0, show(w));
await page.setViewportSize({ width: 868, height: 354 }); await settle(); await toEnd(); w = await where(); check("Try again sideways", small(w), show(w)); await picture("retry-sideways.png");
await page.setViewportSize({ width: 427, height: 430 }); await settle(); await toEnd(); w = await where(); check("Try again with the keyboard open", small(w), show(w)); await picture("retry-keyboard.png");
await page.evaluate(() => { document.getElementById("newChatButton").click(); document.getElementById("chatScroll").scrollTo(0, 0); }); await settle(); await draft(LONG); check("the start page stays where it is", await page.evaluate(() => document.getElementById("chatScroll").scrollTop) === 0); await draft("");
await page.setViewportSize({ width: 1280, height: 800 }); slow = 4; r = await ask("What changed in the news today?"); await page.setViewportSize({ width: 1280, height: 500 }); await settle(); await sleep(150); await toEnd(); w = await where(); check("computer: small space under the last source", small(w), show(w)); await picture("end-computer.png");
for (const [width, scheme] of [[320, "light"], [427, "dark"], [1280, "dark"], [1280, "light"]]) { await page.emulateMedia({ colorScheme: scheme }); await page.setViewportSize({ width, height: width > 700 ? 560 : 700 }); await settle(); await sleep(150); await toEnd(); w = await where(); check(`${width} ${scheme}: fits`, w.wide <= 0 && w.gap < 45, show(w)); await picture(`choice-${width}-${scheme}.png`); }
await page.emulateMedia({ colorScheme: "light" }); check("the choice is big enough to tap", await page.$$eval(".mode-option", (all) => all.every((e) => e.getBoundingClientRect().height >= 30)), JSON.stringify(await page.$$eval(".mode-option", (all) => all.map((e) => [e.getBoundingClientRect().width, e.getBoundingClientRect().height].map(Math.round)))));
// The same page with the old style sheet, to see that this measures what the screenshot shows.
await page.setViewportSize({ width: 427, height: 795 }); await page.addStyleTag({ content: ".messages { padding-bottom: 80px !important; }" }).catch((e) => console.log("no old style", e.message.slice(0, 80))); await toEnd(); console.log("with the old space", show(await where()));
// A computer: no touch, so the cursor waits in the box.
{ const desk = await browser.newContext({ viewport: { width: 1280, height: 700 }, storageState: await context.storageState() }); const phone = page; page = await desk.newPage(); await page.goto(BASE); await page.waitForFunction(() => document.getElementById("modelSelect")?.value === "kevinbellm-27b"); await page.click('.mode-option:has(input[value="fast"])');
  check("computer: ready to type on arrival", true, `${await typing()}`); await page.fill("#promptInput", "A long one please"); await page.keyboard.press("Enter"); await page.waitForFunction(() => document.querySelector(".message-assistant")); await sleep(150); await announced(); await settle();
  check("computer: the cursor is back in the box, and the answer at its start", await typing() && Math.abs(await startAt()) <= 1, `${await typing()} ${await startAt()}`); await page.mouse.move(700, 300); await page.mouse.wheel(0, 400); await sleep(300); check("computer: no second New beside the side menu's", !(await page.isVisible("#headerNewChat")) && await page.isVisible("#newChatButton")); await page.keyboard.press("Control+k"); await settle(); check("computer: Undo by keyboard", await page.isVisible("#undoNotice")); await page.focus("#undoButton"); await page.keyboard.press("Enter"); await settle(); check("computer: and it is back", (await page.$$(".message-assistant")).length === 1); await page.evaluate(() => document.getElementById("chatScroll").scrollTo(0, 500)); check("computer: the wheel scrolls on", (await startAt()) < -300, `${await startAt()}`); page = phone; }
fs.writeFileSync(path.join(OUT, "end.txt"), results.join("\n") + "\n");
await browser.close(); app.kill(); process.exit(0);
