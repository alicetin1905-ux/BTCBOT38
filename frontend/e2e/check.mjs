// Opens every screen in a real browser and compares what it shows with the API.
//
//   uv run python -m tests.dashboard_helpers /tmp/desk.sqlite     (an invented desk)
//   BTCBOT_DB=/tmp/desk.sqlite uv run python -m btcbot.api
//   node frontend/e2e/check.mjs [http://127.0.0.1:8000] [folder for screenshots]
//
// It needs Playwright with Chromium; it is a check for developers, not a part of the program.
import { createRequire } from "node:module";
import { mkdirSync } from "node:fs";

const { chromium } = createRequire(import.meta.url)("playwright");
const [base = "http://127.0.0.1:8000", folder] = process.argv.slice(2);
const pages = ["overview", "scanner", "trial", "committee", "strategies", "trading", "analysis", "events", "memory", "reports", "system"];
const wrong = [];
const check = (ok, text) => ok || wrong.push(text);

const api = async (path) => (await fetch(`${base}/api/v1/${path}`)).json();
/** Every number and text anywhere in an answer. */
const values = (x, out = new Set()) => {
  if (x !== null && typeof x === "object") Object.values(x).forEach((v) => values(v, out));
  else if (x !== null) out.add(String(x));
  return out;
};
const all = async () => {
  const found = new Set();
  const { coins } = await api("dashboard");
  const once = ["market", "scanner", "committee", "strategies", "watching", "ai-trial", "trading", "risk", "events", "memory", "supervisor", "system", "reports"];
  for (const s of once) values(await api(`dashboard/${s}`), found);
  for (const c of coins.slice(0, 2))
    for (const s of ["structure", "liquidity", "orderflow", "btc"]) values(await api(`dashboard/${s}?symbol=${c}`), found);
  const { data } = await api("dashboard/trading");
  for (const p of [...data.open, ...data.closed]) values(await api(`positions/${p.position_id}`), found);
  return found;
};

const browser = await chromium.launch();
const counts = {};
for (const [scheme, width] of [["light", 1360], ["dark", 1360], ["light", 390]]) {
  const context = await browser.newContext({ colorScheme: scheme, viewport: { width, height: 900 } });
  const page = await context.newPage();
  page.on("console", (m) => m.type() === "error" && wrong.push(`${page.url()}: ${m.text()}`));
  page.on("pageerror", (e) => wrong.push(`${page.url()}: ${e.message}`));
  page.on("request", (r) => check(r.url().startsWith(base) || r.url().startsWith("data:"), `asked elsewhere: ${r.url()}`));
  for (const name of pages) {
    const before = await all();
    await page.goto(`${base}/#/${name}`);
    await page.getByText("Live updates").waitFor();
    await page.locator(`nav a[aria-current=page][href="#/${name}"]`).waitFor();
    await page.waitForFunction(() => !/Loading|Waiting for the backend/.test(document.body.innerText));
    const shown = await page.$$eval("data[value]", (all) => all.map((d) => d.getAttribute("value")));
    const after = await all();
    counts[name] = shown.length;
    for (const v of shown) check(before.has(v) || after.has(v), `${name}: ${v} is not in any answer of the API`);
    const seen = await page.evaluate(() => ({
      text: document.body.innerText,
      wide: document.documentElement.scrollWidth - window.innerWidth,
    }));
    check(/PAPER TRADING ONLY/.test(seen.text), `${name}: does not say PAPER TRADING ONLY`);
    check(!/\b(undefined|NaN|null|\[object)\b/.test(seen.text), `${name}: shows ${seen.text.match(/.{0,30}\b(undefined|NaN|null)\b/)?.[0]}`);
    check(seen.wide <= 0, `${name} at ${width}: ${seen.wide} px too wide`);
    if (folder) {
      mkdirSync(folder, { recursive: true });
      await page.screenshot({ path: `${folder}/${name}-${scheme}-${width}.png`, fullPage: true });
    }
  }
  await context.close();
}

// Every trade once, also after the connection was lost and came back.
const context = await browser.newContext();
const page = await context.newPage();
await page.goto(`${base}/#/trading`);
await page.getByText("Live updates").waitFor();
const trades = async () => page.$$eval("[data-id]", (rows) => rows.map((r) => r.getAttribute("data-id")));
const { data } = await api("dashboard/trading");
const expected = [...data.open, ...data.closed].map((p) => p.position_id).sort();
await page.waitForFunction((n) => document.querySelectorAll("[data-id]").length >= n, expected.length);
const once = (await trades()).filter((r) => expected.includes(r)).sort();
check(JSON.stringify(once) === JSON.stringify(expected), `trades shown ${once}, stored ${expected}`);
await page.reload();
await page.waitForFunction((n) => document.querySelectorAll("[data-id]").length >= n, expected.length);
check((await trades()).filter((r) => expected.includes(r)).length === expected.length, "a trade is shown twice after a reload");

// What goes wrong is visible: a part that fails, and a connection that is lost.
const seen = async (text) => page.getByText(text).first().waitFor({ timeout: 8000 }).then(() => true, () => false);
await page.route("**/dashboard/risk", (r) => r.fulfill({
  status: 500, contentType: "application/json",
  body: JSON.stringify({ section: "risk", version: "x", status: "ERROR", generated_at: new Date().toISOString(), as_of: null, missing: ["planted"], data: null }),
}));
await page.routeWebSocket("**/stream", (ws) => {
  const server = ws.connectToServer();
  server.onMessage((m) => { ws.send(m); setTimeout(() => ws.close(), 1500); });
});
await page.goto("about:blank");
await page.goto(`${base}/#/trading`);
check(await seen("This part failed: planted"), "a failed part is not visible");
check(await seen("The connection with the backend is lost"), "a lost connection is not visible");
await browser.close();

console.log(JSON.stringify({ values_compared: counts, wrong }, null, 2));
process.exit(wrong.length ? 1 : 0);
