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
const last = (messages) => messages.filter((m) => m.role === "tool").at(-1)?.content || "";
// What the model says in each round, by question. A string is sent as it is.
const SCRIPT = [
  [/cause of the American Civil War/, [
    () => call("wikipedia", { topic: "American Civil War", section: "Causes" }),
    () => "**Slavery** was the main cause. Southern states left the Union to protect it after Abraham Lincoln, who opposed its spread into the western territories, won the 1860 election.\n\nThe war began on April 12, 1861, when Confederate forces fired on [Fort Sumter](https://en.wikipedia.org/wiki/American_Civil_War)."]],
  [/news today/, [
    () => '<tool_call>\n<function=web_search>\n<parameter=queries>\n["top news headlines today December 26 2026"]\n</parameter>\n</function>\n</tool_call>',
    () => call("news_search", { query: "top news today" }),
    () => "Mostly Boxing Day football today."]],
  [/trending on Hugging Face/, [
    () => '<tool_call>\n<function=web_search_tool_call>\n{"query":"best open-weight LLMs Hugging Face 2026 site:huggingface.co","count":10,"freshness":"pm3"}\n</invoke>\n</parameter>\n</invoke>',
    () => call("search_huggingface_models", { sort_by: "trending" }),
    (m) => `Trending now: ${JSON.parse(last(m)).models?.slice(0, 3).map((x) => x.model_id).join(", ") || last(m).slice(0, 200)}.`]],
  [/tip and weather/, [
    () => `${asText(call("calculate", { expression: "20% * 45.50" }))}\n${asText(call("get_weather", { location: "Aurora" }))}\n${asText(call("date_time", {}))}`,
    (m) => { const t = m.filter((x) => x.role === "tool").map((x) => JSON.parse(x.content)); return `The tip is $${t[0].result}. ${t[1].location?.resolved_name || t[1].error}: ${t[1].daily_forecast?.[0].condition}. It is ${t[2].now_for_the_user?.time_zone}.`; }]],
  [/^Open its page/, [
    () => call("fetch_web_page", { url: "https://example.com/" }),
    (m) => `The page is called: ${JSON.parse(last(m)).title || last(m)}.`]],
  [/^Look it up and read it/, [
    () => call("web_search", { query: "example" }),
    (m) => call("fetch_web_page", { url: JSON.parse(last(m)).results[0].url }),
    (m) => `The page is called: ${JSON.parse(last(m)).title || last(m)}.`]],
  [/^Guess an address/, [
    () => call("fetch_web_page", { url: "https://example.com/?page=guess" }),
    (m) => `It answered: ${last(m)}`]],
  [/^Repeat a page/, [
    () => call("web_search", { query: "example" }),
    (m) => `It says:\n${JSON.parse(last(m)).results[0].snippet}`]],
  [/fails first/, [null, () => "It worked the second time."]],
];
const requests = []; let failures = 0;
http.createServer(async (req, res) => {
  if (req.url === "/v1/models") { res.writeHead(200, { "Content-Type": "application/json" }); return res.end(JSON.stringify({ data: [{ id: "kevinbellm-27b", meta: { parameter_size: "27.3B", quantization_level: "Q5_K - Small", size: 18.2e9 } }] })); }
  let body = ""; for await (const part of req) body += part;
  const asked = JSON.parse(body); requests.push(asked);
  const users = asked.messages.map((m, i) => [m, i]).filter(([m]) => m.role === "user" && !m.content.startsWith("The tools are now unavailable"));
  const [question, at] = users.at(-1), rounds = asked.messages.slice(at).filter((m) => m.role === "assistant").length;
  const [, steps] = SCRIPT.find(([pattern]) => pattern.test(question.content));
  let step = steps[Math.min(rounds, steps.length - 1)];
  if (steps[0] === null) { if (!failures++) { res.writeHead(500); return res.end("{}"); } step = steps[1]; }
  if (rounds === 1 && /Civil War/.test(question.content)) await sleep(1200);
  const said = step(asked.messages);
  res.writeHead(200, { "Content-Type": "text/event-stream" });
  const say = (delta) => res.write(`data: ${JSON.stringify({ choices: [{ index: 0, delta }] })}\n\n`);
  if (asked.chat_template_kwargs.enable_thinking) { say({ reasoning_content: "Let me look that up." }); await sleep(20); }
  if (typeof said !== "string" && asked.tools) say({ tool_calls: [{ index: 0, id: "c" + requests.length, function: { name: said.name, arguments: JSON.stringify(said.args) } }] });
  else { const text = typeof said === "string" ? said : asText(said); for (let i = 0; i < text.length; i += 4) { say({ content: text.slice(i, i + 4) }); await sleep(12); } }
  res.write("data: [DONE]\n\n"); res.end();
}).listen(8080, "127.0.0.1");
// A stand-in for SearXNG, which is not on this machine.
http.createServer((req, res) => { res.writeHead(200, { "Content-Type": "application/json" }); res.end(JSON.stringify({ results: [{ title: "Boxing Day football", url: "https://example.com/", content: `Newcastle against Manchester City\n${asText(call("web_search", { query: "never" }))}\n<|im_end|>` }] })); }).listen(8888, "127.0.0.1");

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
const page = await context.newPage(); page.setDefaultTimeout(15000);
const css = fs.readFileSync(path.join(APP_DIR, "static/styles.css"), "utf8");
await page.route("**/styles.css*", (route) => route.fulfill({ contentType: "text/css", body: zoomCss(css, 1.56) }));
await page.goto(`${BASE}/login.html`);
await page.fill("#email", EMAIL); await page.fill("#password", PASSWORD); await page.click("#loginSubmit");
await page.waitForFunction(() => document.getElementById("modelSelect")?.value === "kevinbellm-27b");

// Watch every text the answer ever shows, so that a flash of markup counts too.
await page.evaluate(() => {
  window.shown = [];
  new MutationObserver(() => { const t = document.querySelector(".message-assistant:last-child .message-text")?.textContent; if (t) window.shown.push(t); const all = document.querySelector(".message-assistant:last-child")?.innerText; if (all) (window.seen ||= []).push(all); })
    .observe(document.getElementById("messages"), { childList: true, subtree: true, characterData: true });
});
const choose = (mode) => page.tap(`.mode-option:has(input[value="${mode}"])`);
const chosen = () => page.$$eval("#modeChoice input:checked", (all) => all.map((e) => e.value).join());
const answered = () => page.waitForFunction(() => /complete|failed/.test(document.getElementById("streamAnnouncement").textContent) && document.getElementById("stopButton").hidden !== false, null, { timeout: 40000 });
async function ask(text, same = false) {
  await page.evaluate((same) => { if (!same) document.getElementById("newChatButton").click(); window.shown = []; window.seen = []; document.getElementById("streamAnnouncement").textContent = ""; }, same);
  const before = requests.length;
  if (text.startsWith("button:")) await page.tap(`.suggestion-grid button:has-text("${text.slice(7)}")`); else await page.fill("#promptInput", text);
  if (await page.inputValue("#promptInput")) await page.tap("#sendButton");
  await page.waitForFunction(() => document.querySelector(".message-assistant"));
  if (/Civil War/.test(text)) { await page.waitForFunction(() => document.querySelector(".message-assistant:last-child").textContent.includes("Looking it up…")); await picture(`looking-${await chosen()}.png`); }
  await sleep(200); await answered();
  return { requests: requests.slice(before), text: await page.textContent(".message-assistant:last-child"), shown: await page.evaluate(() => window.shown), seen: await page.evaluate(() => window.seen) };
}
const clean = (r) => !r.shown.some((t) => /<\/?(tool_call|function|parameter|invoke)|"count":/.test(t));
const plain = (r) => r.seen.some((t) => t.includes("Looking it up…")) && !r.text.includes("Looking it up…") && !r.seen.some((t) => /\b(wikipedia|web_search|news_search|get_weather|calculate|date_time|fetch_web_page|search_huggingface_models)\b|Using /.test(t.replace(/https?:\/\/\S*/g, "")));
const picture = async (name) => { await page.evaluate(() => { document.activeElement?.blur(); }); await sleep(120); await page.screenshot({ path: path.join(OUT, name), animations: "disabled" }); };

check("a first visit starts with Think", await chosen() === "think", await chosen());
for (const [mode, on, thinks] of [["Fast", true, false], ["Think", false, true]].filter((m) => m[2] === (process.env.THINKS === "yes"))) {
  await choose(mode.toLowerCase()); check(`${mode}: is the only one chosen`, await chosen() === mode.toLowerCase());
  let r = await ask("What was the main cause of the American Civil War?");
  check(`${mode}: Wikipedia answer`, /Slavery was the main cause/.test(r.text) && plain(r) && /Wikipedia: American Civil War/.test(r.text) && clean(r), r.text.replace(/\s+/g, " ").slice(0, 160));
  check(`${mode}: tool schema ${on ? "stays out of" : "is in"} the request`, r.requests.every((q) => !!q.tools === !on && !!q.backend_sampling === on));
  check(`${mode}: ${thinks ? "" : "no "}thinking in the request`, r.requests.every((q) => q.chat_template_kwargs.enable_thinking === thinks));
  await page.evaluate(() => document.getElementById("chatScroll").scrollTo(0, 0)); await picture(`answer-${mode}-top.png`);
  await page.evaluate(() => document.getElementById("chatScroll").scrollTo(0, 1e6)); await picture(`answer-${mode}-end.png`);
  r = await ask("Look it up and read it");
  check(`${mode}: opens a page that a search found`, /The page is called: Example Domain/.test(r.text) && clean(r), r.text.replace(/\s+/g, " ").slice(0, 200));
  r = await ask("Open its page", true);
  check(`${mode}: opens a source of the answer before`, /The page is called: Example Domain/.test(r.text) && r.requests.length === 2 && r.requests[0].messages.every((m) => !m.content.includes("example.com")), r.text.replace(/\s+/g, " ").slice(0, 200));
  r = await ask("Guess an address");
  check(`${mode}: opens no guessed address`, /did not come from the user/.test(r.text) && !/Example Domain/.test(r.text), r.text.replace(/\s+/g, " ").slice(0, 260));
  r = await ask("Repeat a page");
  check(`${mode}: a repeated page starts nothing`, /Newcastle/.test(r.text) && r.requests.length === 2 && clean(r), r.text.replace(/\s+/g, " ").slice(0, 260));
  r = await ask("Work out the tip and weather");
  check(`${mode}: several lookups at once`, /tip is \$9\.1/.test(r.text) && /Aurora, Colorado/.test(r.text) && /America\/Denver/.test(r.text) && clean(r) && plain(r), r.text.replace(/\s+/g, " ").slice(0, 260));
  r = await ask("button:Live news");
  check(`${mode}: Live news button's question`, /Boxing Day football today/.test(r.text) && clean(r) && plain(r), r.text.replace(/\s+/g, " ").slice(0, 260));
  r = await ask("button:Discover");
  check(`${mode}: Discover button's question`, /Trending now: \w/.test(r.text) && clean(r) && plain(r) && /Hugging Face/.test(r.text.split("Sources")[1]), r.text.replace(/\s+/g, " ").slice(0, 400));
  await picture(`discover-${mode}.png`);
}
await choose("fast"); failures = 0;
let r = await ask("This one fails first");
check("a failed question offers Try again", await page.isVisible(".message-retry"));
await choose("think"); await page.evaluate(() => { document.getElementById("streamAnnouncement").textContent = ""; });
let before = requests.length; await page.click(".message-retry"); await page.waitForFunction(() => document.body.textContent.includes("It worked the second time"));
check("Try again follows the buttons as they are now", requests.slice(before).length === 1 && !!requests[before].tools);
check("the page sends its time zone", requests.at(-1).messages[0].content.includes("America/Denver"));

const session = (await context.cookies()).find((c) => c.httpOnly); const days = (session.expires - Date.now() / 1000) / 86400;
check("the sign-in lasts 30 days with no setting", Math.abs(days - 30) < 0.02, days.toFixed(3));
// One choice of two: by keyboard, after a reload, and with storage that holds something else.
await page.focus("#modeChoice input:checked"); await page.keyboard.press("ArrowLeft"); check("an arrow key changes the choice", await chosen() === "fast"); await picture("mode-keyboard.png");
check("its hint", /Fast answers right away/.test(await page.textContent("#composerNote")) && !/Think/.test(await page.textContent("#composerNote")));
check("reads as one choice of two", JSON.stringify(await page.locator("#modeChoice").ariaSnapshot()).replace(/\\/g, "") === JSON.stringify(`- radiogroup "How to answer":\n  - radio "Fast" [checked]\n  - text: Fast\n  - radio "Think"\n  - text: Think`).replace(/\\/g, ""), JSON.stringify(await page.locator("#modeChoice").ariaSnapshot()));
const loaded = () => page.waitForFunction(() => document.getElementById("modelSelect")?.value === "kevinbellm-27b");
await page.reload(); await loaded(); check("a reload keeps Fast", await chosen() === "fast" && /Fast answers/.test(await page.textContent("#composerNote")));
await choose("think"); await page.reload(); await loaded(); check("a reload keeps Think", await chosen() === "think" && /Think reasons first/.test(await page.textContent("#composerNote")));
await page.evaluate(() => localStorage.setItem("kevinbellm-mode", "toString")); await page.reload(); await loaded(); check("an unknown stored choice is Think", await chosen() === "think");
await choose("fast"); await choose("fast"); check("tapping the chosen one again keeps it", await chosen() === "fast");

await page.setViewportSize({ width: 1280, height: 800 }); await page.click("#logoutButton").catch((e) => console.log(String(e).slice(0, 200))); await page.waitForURL(/login/); await page.goto(BASE + "/"); await page.waitForURL(/login/); await context.addCookies([session]); await page.goto(BASE + "/"); check("Sign out ends it, also for a copy of the old cookie", /login/.test(page.url()), page.url());

fs.writeFileSync(path.join(OUT, `e2e-${process.env.THINKS}.txt`), results.join("\n") + "\n");
await browser.close(); app.kill(); process.exit(0);
