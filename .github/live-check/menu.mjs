// The side menu at many phone sizes, before and after, and on a computer.
import http from "node:http"; import fs from "node:fs"; import path from "node:path"; import { chromium } from "playwright-core";
const OUT = process.env.OUT, DIRS = { before: process.env.BEFORE, after: process.env.AFTER };
const TYPES = { ".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml" };
const serve = (dir) => new Promise((ok) => { const s = http.createServer((req, res) => {
  const url = new URL(req.url, "http://x"); const json = (v) => { res.writeHead(200, { "Content-Type": "application/json" }); res.end(JSON.stringify(v)); };
  if (url.pathname === "/api/auth/session") return json({ authenticated: true, csrf_token: "0123456789abcdef", user: { name: "KevinBeLLM Admin", email: "admin@kevinbellm.local" } });
  if (url.pathname === "/api/models") return json({ default_model: "kevinbellm-27b", fast_mode_available: true, models: [{ id: "kevinbellm-27b", name: "kevinbellm-27b", size: 18.2e9, parameter_size: "27.3B", quantization: "Q5_K - Small", recommended: true }] });
  const file = path.join(dir, url.pathname === "/" ? "index.html" : url.pathname); if (!fs.existsSync(file)) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { "Content-Type": TYPES[path.extname(file)] || "application/octet-stream" }); res.end(fs.readFileSync(file)); }).listen(0, "127.0.0.1", () => ok(s)); });
const zoomCss = (css, zoom) => `${css.replace(/font-size:\s*([^;]+);/g, (all, v) => (/^[\d.]+em$/.test(v.trim()) ? all : `font-size: calc((${v}) * ${zoom});`))}\nbody { font-size: calc(16px * ${zoom}); font-family: Roboto, sans-serif; }\n`;
const servers = { before: await serve(DIRS.before), after: await serve(DIRS.after) };
const browser = await chromium.launch({ channel: "chrome", args: ["--font-render-hinting=none"] });
async function open(which, width, height, zoom, dpr, phone, theme = "light") {
  const context = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: dpr, isMobile: phone, hasTouch: phone, colorScheme: theme, reducedMotion: "reduce" });
  const page = await context.newPage(); const css = fs.readFileSync(path.join(DIRS[which], "styles.css"), "utf8");
  await page.route("**/styles.css*", (r) => r.fulfill({ contentType: "text/css", body: zoomCss(css, zoom) }));
  await page.goto(`http://127.0.0.1:${servers[which].address().port}/`); await page.waitForFunction(() => document.getElementById("modelSelect").value === "kevinbellm-27b");
  if (await page.isVisible("#sidebarToggle")) { await page.click("#sidebarToggle"); await page.waitForTimeout(260); }
  return { page, context };
}
function look() {
  const bar = document.getElementById("sidebar"), H = innerHeight, box = (el) => el.getBoundingClientRect(), B = box(bar);
  const inner = [...bar.querySelectorAll("*")].filter((el) => /auto|scroll/.test(getComputedStyle(el).overflowY) && el.scrollHeight > el.clientHeight + 1).map((el) => `${el.className} ${el.scrollHeight}>${el.clientHeight}`);
  const rows = [...bar.querySelectorAll(".tool-list li")];
  const wide = [...bar.querySelectorAll(".tool-list strong")].filter((el) => { const r = document.createRange(); r.selectNodeContents(el); return r.getClientRects().length > 1 || box(r).right > B.right - 8; }).map((el) => el.textContent);
  const cut = [...bar.querySelectorAll(".tool-list small, .privacy-card p")].filter((el) => el.checkVisibility() && el.scrollWidth > el.clientWidth + 1).map((el) => el.textContent.trim());
  return `${bar.scrollHeight <= bar.clientHeight + 1 && !inner.length ? "FITS   " : "scrolls"} ${bar.scrollHeight} of ${bar.clientHeight} ${inner} spare ${Math.round(box(bar.querySelector(".sidebar-footer")).top - box(bar.querySelector(".privacy-card")).bottom)} rows ${rows[0] ? Math.round(box(rows[0]).height) : 0} px; wrapped or off: ${wide.join(", ") || "none"}; cut: ${cut.join(" / ") || "none"}`;
}
const jobs = []; const lines = [];
for (const which of ["after"]) for (const [w, h] of [[320, 640], [360, 700], [375, 667], [390, 760], [412, 780], [427, 795], [430, 840], [427, 400], [740, 300]]) for (const z of [1, 1.3, 1.56, 2]) jobs.push([which, w, h, z, 1, true]);
for (const which of ["after"]) for (const [w, h] of [[1280, 800], [1440, 900], [1920, 1080], [820, 1180]]) jobs.push([which, w, h, 1, 1, false]);
await Promise.all(Array.from({ length: 4 }, async () => { while (jobs.length) { const j = jobs.shift(); const { page, context } = await open(...j); lines.push(`${String(j[1]).padStart(4)}x${j[2]} x${j[3]} ${j[0].padEnd(6)} ${await page.evaluate(look)}`); await context.close(); } }));
fs.writeFileSync(path.join(OUT, "menu.txt"), lines.sort().join("\n") + "\n");
for (const [name, ...j] of [["menu-his", "after", 427, 795, 1.56, 2.25, true], ["menu-his-dark", "after", 427, 795, 1.56, 1.25, true, "dark"], ["menu-computer", "after", 1440, 900, 1, 1, false], ["menu-computer-before", "before", 1440, 900, 1, 1, false], ["menu-small", "after", 360, 700, 1.56, 1.25, true], ["menu-tablet", "after", 700, 900, 1, 1, false], ["menu-x", "after", 360, 700, 1, 1.25, true]]) {
  const { page, context } = await open(...j); await page.screenshot({ path: path.join(OUT, `${name}.png`), animations: "disabled" }); await context.close(); }
await browser.close(); process.exit(0);
