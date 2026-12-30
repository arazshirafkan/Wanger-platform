/**
 * The compiled SDK against the real platform: `npm run build && node --import tsx --test test/live.ts`.
 * Needs PostgreSQL with an empty database in WP_DATABASE_URL, and uv. Port 8010 must be free.
 */
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import path from "node:path";
import { after, before, test } from "node:test";

import { WangerAuth } from "../dist/browser.js";
import { request, TokenVerifier, verifyWebhook, type WangerError, WangerPlatform, type WebhookEvent } from "../dist/index.js";

const backend = path.resolve(import.meta.dirname, "../../../backend");
const API = "http://localhost:8010";
const OWNER = "owner@example.com";
const CALLBACK = "http://localhost:5173/callback";
const env = { ...process.env, WP_PUBLIC_URL: API, WP_OWNER_EMAILS: OWNER, WP_ADMIN_LOGIN_METHODS: "password", WP_WORKER_IDLE_SECONDS: "1", WP_ALLOW_PRIVATE_TARGETS: "true" };
const run = (...command: string[]) => ["run", "-q", "wanger-platform", ...command];

const SCOPES = [
  "users:read", "users:link", "entitlements:read", "usage:write", "credits:consume", "notifications:send", "notifications:manage",
  "webhooks:manage", "events:publish", "config:read", "status:write", "analytics:write",
];

let log = "";
let key = "";
let server: ReturnType<typeof spawn>;
let auth: WangerAuth;
let bots: WangerPlatform;
const admin = <T>(method: string, url: string, body?: unknown) =>
  request<T>({ baseUrl: API, token: () => auth.token() }, method, url, { body });

async function until<T>(check: () => T | Promise<T>, what: string): Promise<NonNullable<T>> {
  for (let i = 0; i < 150; i++) {
    const found = await check();
    if (found) return found;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`waited too long for ${what}\n${log.slice(-2000)}`);
}

/** Just enough of a browser for the sign-in pages: cookies and the hidden form token. */
class Visitor {
  cookies = new Map<string, string>();
  async go(url: string, form?: Record<string, string>): Promise<Response> {
    const response = await fetch(new URL(url, API), {
      method: form ? "POST" : "GET",
      body: form && new URLSearchParams(form),
      headers: { cookie: [...this.cookies].map(([k, v]) => `${k}=${v}`).join("; "), ...(form && { origin: API }) },
      redirect: "manual",
    });
    for (const cookie of response.headers.getSetCookie()) {
      const [, name, value] = /^([^=]+)=([^;]*)/.exec(cookie)!;
      this.cookies.set(name!, value!);
    }
    return response;
  }
  async submit(page: string, form: Record<string, string>): Promise<Response> {
    const csrf = /name="csrf" value="([^"]+)"/.exec(await (await this.go(page)).text())![1]!;
    return this.go(page.split("?")[0]!, { csrf, ...form });
  }
}

before(async () => {
  for (const command of ["migrate", "seed"]) {
    const done = spawnSync("uv", run(command), { cwd: backend, env, encoding: "utf8" });
    assert.equal(done.status, 0, done.stderr);
  }
  server = spawn("uv", run("serve", "--port", "8010"), { cwd: backend, env });
  server.stdout!.on("data", (chunk) => (log += chunk));
  server.stderr!.on("data", (chunk) => (log += chunk));
  await until(() => fetch(`${API}/readyz`).then((r) => r.ok, () => false), "the API");
});
after(() => void server?.kill());

test("a browser app signs in and renews its token", async () => {
  const store = new Map<string, string>();
  Object.assign(globalThis, {
    sessionStorage: { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v), removeItem: (k: string) => store.delete(k) },
  });
  const visitor = new Visitor();
  const password = "a long enough password 1";
  await visitor.submit("/register", { email: OWNER, password, name: "Owner" });
  const token = await until(() => /verify-email\?token=([\w-]+)/.exec(log)?.[1], "the mail");
  await visitor.submit(`/verify-email?token=${token}`, { token });
  assert.equal((await visitor.submit("/login", { email: OWNER, password, next: "" })).status, 200);

  auth = new WangerAuth({ issuer: API, clientId: "wanger-dashboard", redirectUri: CALLBACK, scope: "openid email offline_access account admin" });
  const answer = await visitor.go(await auth.loginUrl("/plans"));
  assert.equal(answer.status, 303, await answer.text());
  assert.equal(await auth.handleCallback(new URL(answer.headers.get("location")!).search), "/plans");

  const claims = await new TokenVerifier({ issuer: API, product: "wanger-id" }).verify(await auth.token(), "admin");
  assert.equal((await admin<{ id: string }>("GET", "/v1/me")).id, claims.sub);
  await assert.rejects(new TokenVerifier({ issuer: API, product: "bots" }).verify(await auth.token()), /another product/);

  const first = await auth.token();
  const now = Date.now;
  Date.now = () => now() + 3_600_000;
  try {
    const [a, b] = await Promise.all([auth.token(), auth.token()]);
    assert.equal(a, b);
    assert.notEqual(a, first);
  } finally {
    Date.now = now;
  }
});

test("a product server uses every call", async () => {
  ({ key } = await admin<{ key: string }>("POST", "/v1/admin/products/bots/keys", { name: "live test", scopes: SCOPES }));
  bots = new WangerPlatform({ baseUrl: API, token: key });

  const user = await bots.users.fromTelegram({ telegram_user_id: 4242, display_name: "Sara", locale: "en" });
  assert.equal((await bots.users.fromTelegram({ telegram_user_id: 4242 })).id, user.id);
  assert.equal((await bots.users.get(user.id)).id, user.id);
  await assert.rejects(bots.users.linkTelegram(4242, "wrongcode"), (e: WangerError) => e.status >= 400 && e.code !== "bad_gateway");

  await admin("POST", `/v1/admin/users/${user.id}/credits`, { amount: 100, reason: "live test", idempotency_key: "live-test-1" });
  assert.equal((await bots.credits.balance(user.id)).balance, 100);
  assert.equal((await bots.credits.consume(user.id, 30, "ai")).balance, 70);
  await assert.rejects(bots.credits.spend(user.id, 20, "ai", async () => { throw new Error("model is down"); }), /model is down/);
  assert.equal((await bots.credits.balance(user.id)).balance, 70);
  await assert.rejects(bots.credits.consume(user.id, 1000, "ai"), (e: WangerError) => e.code === "insufficient_credits" && e.requestId !== "");

  await admin("PUT", `/v1/admin/users/${user.id}/entitlements/bots/exports`, { enabled: true, limit_value: 2, period: "day", reason: "live test" });
  assert.equal((await bots.entitlements.check(user.id, "exports")).allowed, true);
  assert.ok((await bots.entitlements.list(user.id)).some((e) => e.feature === "exports"));
  await bots.recordUsage(user.id, "exports", 2);
  await assert.rejects(bots.recordUsage(user.id, "exports"), (e: WangerError) => e.code === "quota_exceeded");

  await bots.notifications.define("bots.ready", { category: "transactional", texts: { fa: { title: "آماده", body: "{file}" }, en: { title: "Ready", body: "{file}" } } });
  const sent = await bots.notifications.send({ user_id: user.id, event: "bots.ready", values: { file: "a.pdf" }, send_at: new Date(Date.now() + 3_600_000).toISOString() });
  await bots.notifications.cancel(sent.id);

  const today = new Date().toISOString().slice(0, 10);
  await bots.reportCost({ day: today, provider: "gemini", metric: "tokens", quantity: 10, cost_micros: 5 });
  await admin("PUT", "/v1/admin/analytics/bots/definitions/opened", { description: "Opened", properties: {} });
  const result = await bots.track([{ name: "opened", occurred_at: new Date().toISOString(), properties: {} }]);
  assert.equal(result.accepted, 1);
  await admin("PUT", "/v1/admin/status/components/helper", { product_slug: "bots", name_fa: "ربات", name_en: "Bot", heartbeat_seconds: 300, public: true });
  await bots.heartbeat("helper");

  await admin("PUT", "/v1/admin/config/bots/flags/new_menu", { enabled: true, percentage: 100 });
  await admin("PUT", "/v1/admin/config/bots/settings/limit", { value: { max: 3 } });
  assert.equal(await bots.flag("new_menu", user.id), true);
  assert.deepEqual(await bots.setting("limit", null), { max: 3 });
  assert.deepEqual(await bots.config(), { flags: { new_menu: true }, settings: { limit: { max: 3 } } });
});

test("a signed webhook arrives", async () => {
  const received: { body: string; signature: string }[] = [];
  const receiver = createServer(async (incoming, response) => {
    let body = "";
    for await (const chunk of incoming) body += chunk;
    received.push({ body, signature: String(incoming.headers["wanger-signature"]) });
    response.end();
  }).listen(0, "127.0.0.1");
  try {
    await until(() => receiver.address(), "the receiver");
    const url = `http://127.0.0.1:${(receiver.address() as AddressInfo).port}/hook`;
    const { secret } = await request<{ secret: string }>({ baseUrl: API, token: key }, "POST", "/v1/webhook-endpoints", { body: { url, event_types: ["bots.*"] } });
    const { event_id } = await bots.publish("bots.finished", { file: "a.pdf" });
    const { body, signature } = await until(() => received[0], "the webhook");
    const event: WebhookEvent = await verifyWebhook(body, signature, secret);
    assert.deepEqual([event.id, event.type, event.data], [event_id, "bots.finished", { file: "a.pdf" }]);
    await assert.rejects(verifyWebhook(`${body} `, signature, secret), /wrong/);
  } finally {
    receiver.close();
  }
});
