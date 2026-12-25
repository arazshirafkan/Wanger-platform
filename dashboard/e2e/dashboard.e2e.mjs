/**
 * The whole product in a real browser: `node e2e/dashboard.e2e.mjs`.
 * Needs PostgreSQL with an empty database (WP_DATABASE_URL) and Playwright with Chromium, and psql. Builds nothing itself:
 * run `VITE_PLATFORM_URL=http://localhost:8000 npm run build` first. Screenshots go to E2E_SCREENSHOTS, if set.
 */
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import path from "node:path";

const { chromium } = createRequire(import.meta.url)("playwright");
const root = path.resolve(import.meta.dirname, "..");
const backend = path.resolve(root, "../backend");
const shots = process.env.E2E_SCREENSHOTS;
const SITE = "http://localhost:5173";
const API = "http://localhost:8000";
const OWNER = "owner@example.com";
const PASSWORD = "a long enough password 1";

const env = { ...process.env, WP_OWNER_EMAILS: OWNER, WP_ADMIN_LOGIN_METHODS: "password,google", WP_WORKER_IDLE_SECONDS: "1" };
for (const command of ["migrate", "seed"]) {
  const done = spawnSync("uv", ["run", "-q", "wanger-platform", command], { cwd: backend, env, encoding: "utf8" });
  assert.equal(done.status, 0, done.stderr);
}
let log = "";
const api = spawn("uv", ["run", "-q", "wanger-platform", "serve"], { cwd: backend, env });
api.stdout.on("data", (chunk) => (log += chunk));
api.stderr.on("data", (chunk) => (log += chunk));

// Serve the build the way Cloudflare Pages does: with its _headers and with index.html for unknown paths.
const headers = Object.fromEntries(
  readFileSync(`${root}/dist/_headers`, "utf8").split("\n").slice(1).filter((line) => line.startsWith("  ")).slice(0, 5)
    .map((line) => line.trim().split(/: (.*)/s).slice(0, 2)),
);
delete headers["Strict-Transport-Security"];
const types = { ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".html": "text/html" };
const site = createServer((request, response) => {
  const wanted = path.join(root, "dist", path.normalize(new URL(request.url, SITE).pathname));
  const file = path.extname(wanted) && existsSync(wanted) ? wanted : `${root}/dist/index.html`;
  response.writeHead(200, { "Content-Type": types[path.extname(file)], ...headers }).end(readFileSync(file));
}).listen(5173);

async function until(check, what) {
  for (let i = 0; i < 100; i++) {
    const found = await check();
    if (found) return found;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`waited too long for ${what}`);
}

const browser = await chromium.launch();
const problems = [];
async function visitor() {
  const context = await browser.newContext({ locale: "en-GB", viewport: { width: 1280, height: 900 }, deviceScaleFactor: shots ? 2 : 1 });
  const page = await context.newPage();
  page.setDefaultTimeout(10_000);
  page.on("console", (message) => message.type() === "error" && problems.push(message.text()));
  page.on("pageerror", (error) => problems.push(String(error)));
  return page;
}
const shot = async (page, name) => shots && page.screenshot({ path: `${shots}/${name}.png`, fullPage: true });

async function join(page, email) {
  await page.goto(`${API}/register?lang=en`);
  await page.fill("[name=email]", email);
  await page.fill("[name=password]", PASSWORD);
  await page.click("form[action='/register'] button, main form button:not(.secondary)");
  const token = await until(() => log.split(`--- mail to ${email}:`)[1]?.match(/verify-email\?token=([\w-]+)/)?.[1], "the mail");
  await page.goto(`${API}/verify-email?token=${token}`);
  await page.click("form[action='/verify-email'] button");
  await page.waitForURL(/notice=verified/);
}
async function signIn(page, email) {
  await page.goto(SITE);
  await page.getByRole("button", { name: "English" }).click();
  await page.getByRole("button", { name: "Sign in with Wanger ID" }).click();
  await page.fill("[name=email]", email);
  await page.fill("[name=password]", PASSWORD);
  await shot(page, "login");
  await page.click("form[action^='/login'] button, main form button:not(.secondary)");
  await page.getByRole("heading", { name: "Plan and credits" }).waitFor();
}
const menu = (page, name) => page.locator("aside").getByRole("link", { name: new RegExp(`^${name}( \\(.*)?$`) }).click();

try {
  await until(() => fetch(`${API}/readyz`).then((r) => r.ok, () => false), "the API");

  const user = await visitor();
  await join(user, "user@example.com");
  await signIn(user, "user@example.com");
  assert.equal(await user.getByText("Administration").count(), 0, "a normal user has no administration menu");

  const owner = await visitor();
  await join(owner, OWNER);
  await signIn(owner, OWNER);

  // The owner decides what a plan holds and makes a code; the user redeems it.
  await menu(owner, "Plans");
  const studio = owner.locator("section.card", { hasText: "(studio)" });
  await studio.getByLabel("Features").fill("academy exports 20 month");
  await studio.getByRole("button", { name: "Save" }).click();
  await studio.getByText("Done").waitFor();
  await owner.getByText("New code").click();
  await owner.getByLabel("Code", { exact: true }).fill("WELCOME");
  await owner.getByLabel("Credits", { exact: true }).fill("500");
  await owner.locator("[name=plan_code]").selectOption("studio");
  await owner.getByRole("button", { name: "Create" }).click();
  await owner.getByRole("cell", { name: "WELCOME" }).waitFor();
  await shot(owner, "plans");

  await user.getByLabel("Code").fill("WELCOME");
  await user.getByRole("button", { name: "Redeem" }).click();
  await user.locator(".tile", { hasText: "500" }).waitFor();
  await shot(user, "overview");

  // Support: the internal note stays inside.
  await menu(user, "Support");
  await user.getByLabel("Subject").fill("Cannot export");
  await user.getByLabel("Description").fill("The export button does nothing");
  await user.getByRole("button", { name: "Send" }).click();
  await user.getByRole("heading", { name: /Cannot export/ }).waitFor();
  await user.setInputFiles("input[type=file]", { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("steps") });
  await user.getByRole("button", { name: "Upload" }).click();
  await user.getByRole("button", { name: /notes.txt/ }).waitFor();
  await menu(owner, "Support desk");
  await owner.getByRole("link", { name: /Cannot export/ }).click();
  await owner.getByLabel("Message").fill("secret internal remark");
  await owner.getByLabel(/Internal note/).check();
  await owner.getByRole("button", { name: "Send" }).click();
  await owner.locator(".message.internal", { hasText: "secret internal remark" }).waitFor();
  await owner.getByLabel("Message").fill("Fixed, please try again");
  await owner.getByRole("button", { name: "Send" }).click();
  await owner.getByText("Fixed, please try again").waitFor();
  await shot(owner, "ticket");
  await user.reload(); // tokens are gone, the session is not: signs in again without a question
  await user.getByText("Fixed, please try again").waitFor();
  assert.ok(!(await user.content()).includes("secret internal remark"));
  await menu(user, "Notifications");
  await user.locator("table .unread").first().waitFor();
  await shot(user, "notifications");

  // A product gets a key; the key works and its events draw a chart.
  await menu(owner, "Products");
  await owner.getByRole("link", { name: "Wanger Academy" }).click();
  await owner.getByText("New key").click();
  const form = owner.locator("details", { hasText: "New key" });
  await form.getByLabel("Name").fill("server");
  await form.locator("[name=environment]").selectOption("live");
  await form.getByLabel("analytics:write").check();
  await form.getByRole("button", { name: "Create key" }).click();
  const key = await owner.locator(".secret code").textContent();
  await owner.goto(`${SITE}/admin/analytics`);
  await owner.getByLabel("Product").selectOption({ label: "Wanger Academy" });
  await owner.getByText("Define an event").click();
  await owner.getByLabel(/^Name/).fill("lesson_finished");
  await owner.getByLabel("Description").fill("A lesson was finished");
  await owner.getByLabel("Properties").fill("minutes=integer");
  await owner.getByRole("button", { name: "Save" }).click();
  await owner.getByRole("cell", { name: "lesson_finished" }).waitFor();
  const events = Array.from({ length: 40 }, (_, i) => ({ id: crypto.randomUUID(), name: "lesson_finished", properties: { minutes: 5 }, occurred_at: new Date(Date.now() - (i % 6) ** 2 * 3_600_000 * 4).toISOString() }));
  const sent = await fetch(`${API}/v1/analytics/events`, { method: "POST", headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" }, body: JSON.stringify({ events }) });
  assert.equal((await sent.json()).accepted, 40);
  // Daily counts are made once an hour; do not wait for it.
  const sql = (query) => spawnSync("psql", [env.WP_DATABASE_URL, "-Atc", query], { encoding: "utf8" }).stdout.trim();
  sql("UPDATE core.jobs SET status = 'pending', run_at = now() WHERE kind = 'analytics.roll_up'");
  await until(() => sql("SELECT count(*) FROM analytics.daily_metrics") !== "0", "the daily counts");
  await owner.reload();
  await owner.getByLabel("Product").selectOption({ label: "Wanger Academy" });
  await owner.locator(".chart svg").first().hover();
  await owner.locator(".chart .readout strong").first().waitFor();
  await shot(owner, "analytics");

  for (const name of ["Overview", "Users", "Service status", "Outside applications", "Audit log", "My account", "Developers"]) {
    await menu(owner, name);
    await owner.locator("main h1").waitFor();
    await owner.waitForLoadState("networkidle");
    assert.equal(await owner.locator("main > .error, main .card > .error").count(), 0, name);
  }
  await menu(owner, "Users");
  await owner.getByRole("link", { name: "user@example.com" }).click();
  await owner.getByText("Adjust credits").click();
  const adjust = owner.locator("details", { hasText: "Adjust credits" }).first();
  await adjust.getByLabel(/Amount/).fill("-100");
  await adjust.getByLabel(/Reason/).fill("correction");
  await adjust.getByRole("button", { name: "Record" }).click();
  await owner.locator(".tile", { hasText: "400" }).waitFor();

  // Persian, on a phone, with nothing wider than the screen.
  await user.setViewportSize({ width: 390, height: 844 });
  await user.getByRole("button", { name: "Menu" }).click();
  await user.getByRole("button", { name: "فارسی" }).click();
  for (const place of ["/", "/tickets", "/notifications", "/account", "/developer"]) {
    await user.goto(SITE + place);
    await user.locator("main h1").waitFor();
    await user.waitForLoadState("networkidle");
    const wide = await user.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    assert.ok(wide <= 0, `${place} is ${wide}px too wide on a phone`);
    await shot(user, `phone${place.replace("/", "-")}`);
  }
  for (const place of ["/status", "/account"]) {
    await user.goto(API + place);
    assert.ok((await user.evaluate(() => document.documentElement.scrollWidth - innerWidth)) <= 0, place);
    await shot(user, `hosted${place.replace("/", "-")}`);
  }
  await user.goto(`${API}/docs`);
  await user.waitForLoadState("networkidle");
  await shot(user, "docs");

  await user.goto(SITE);
  await user.getByRole("button", { name: "فهرست" }).click();
  await user.getByRole("button", { name: "خروج" }).click();
  await user.getByRole("button", { name: "ورود با حساب وانگر" }).waitFor();

  // Expected refusals: a user who is not staff, and someone without a developer account.
  const unexpected = problems.filter((text) => !/status of 40[34]/.test(text));
  assert.deepEqual(unexpected, [], "the browser reported problems");
  console.log("the end-to-end test passed");
} catch (error) {
  console.error(log.split("\n").filter((line) => line.includes("ERROR")).slice(-3).join("\n"));
  for (const context of browser.contexts()) for (const page of context.pages()) await page.screenshot({ path: `${shots ?? "."}/failed-${contextIndex(context)}.png` });
  throw error;
} finally {
  await browser.close();
  site.close();
  api.kill();
}

function contextIndex(context) {
  return browser.contexts().indexOf(context);
}
