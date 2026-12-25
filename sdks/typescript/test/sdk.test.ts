import assert from "node:assert/strict";
import { createHmac, webcrypto } from "node:crypto";
import { afterEach, test } from "node:test";

import { WangerAuth } from "../src/browser.js";
import { base64url, utf8 } from "../src/crypto.js";
import { TokenVerifier, verifyWebhook, WangerError, WangerPlatform } from "../src/index.js";

type Answer = { status: number; body?: unknown; headers?: Record<string, string> } | Error;

function platform(...answers: Answer[]) {
  const seen: { url: string; method: string; body: any; auth: string }[] = [];
  const fetch = (async (url: string, init: RequestInit) => {
    seen.push({
      url,
      method: init.method!,
      body: init.body ? JSON.parse(init.body as string) : undefined,
      auth: (init.headers as Record<string, string>).Authorization!,
    });
    const answer = answers.shift() ?? { status: 200, body: {} };
    if (answer instanceof Error) throw answer;
    return new Response(answer.body === undefined ? null : JSON.stringify(answer.body), {
      status: answer.status,
      headers: { "content-type": "application/json", ...answer.headers },
    });
  }) as typeof globalThis.fetch;
  return { seen, client: new WangerPlatform({ baseUrl: "https://p.test/", token: "wk_test_x", fetch }) };
}

const refusal = (code: string) => ({ error: { code, message: "no", request_id: "r1", details: { left: 1 } } });

test("a repeated write keeps its idempotency key", async () => {
  const { seen, client } = platform(new TypeError("network"), { status: 503 }, { status: 200, body: { balance: 5 } });
  assert.deepEqual(await client.credits.consume("u1", 2, "ai"), { balance: 5 });
  assert.equal(seen.length, 3);
  assert.equal(new Set(seen.map((s) => s.body.idempotency_key)).size, 1);
  assert.equal(seen[0]!.url, "https://p.test/v1/credits/consume");
  assert.equal(seen[0]!.auth, "Bearer wk_test_x");
});

test("refusals are not repeated and carry the code", async () => {
  const { seen, client } = platform({ status: 402, body: refusal("insufficient_credits") });
  await assert.rejects(client.credits.consume("u1", 2, "ai"), (error: WangerError) => {
    assert.equal(error.code, "insufficient_credits");
    assert.deepEqual(error.details, { left: 1 });
    return true;
  });
  assert.equal(seen.length, 1);
});

test("writes without a key are sent once", async () => {
  const { seen, client } = platform({ status: 503 });
  await assert.rejects(client.publish("course.finished"));
  assert.equal(seen.length, 1);
});

test("spend refunds when the work fails", async () => {
  const { seen, client } = platform({ status: 200, body: { transaction_id: "t1" } }, { status: 200, body: {} });
  await assert.rejects(client.credits.spend("u1", 2, "ai", async () => { throw new Error("model is down"); }), /model is down/);
  assert.deepEqual(seen.map((s) => s.url.split("/").pop()), ["consume", "refund"]);
  assert.equal(seen[1]!.body.idempotency_key, "refund:t1");
});

test("webhook signatures", async () => {
  const body = JSON.stringify({ id: "e1", type: "user.deleted", data: { نام: "x" } });
  const sign = (t: number, secret = "s", text = body) => `t=${t},v1=${createHmac("sha256", secret).update(`${t}.${text}`).digest("hex")}`;
  const now = Math.floor(Date.now() / 1000);
  assert.equal((await verifyWebhook(body, sign(now), "s")).id, "e1");
  await assert.rejects(verifyWebhook(body, sign(now, "other"), "s"), /wrong/);
  await assert.rejects(verifyWebhook(body + " ", sign(now), "s"), /wrong/);
  await assert.rejects(verifyWebhook(body, sign(now - 900), "s"), /too old/);
  await assert.rejects(verifyWebhook(body, null, "s"), /missing/);
});

test("access tokens verify offline", async () => {
  const pair = (await webcrypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"])) as CryptoKeyPair;
  const jwk = { ...(await webcrypto.subtle.exportKey("jwk", pair.publicKey)), kid: "k1" };
  let loads = 0;
  const fetch = (async () => { loads++; return Response.json({ keys: [jwk] }); }) as unknown as typeof globalThis.fetch;
  const verifier = new TokenVerifier({ issuer: "https://p.test", product: "duo", fetch });
  const now = Math.floor(Date.now() / 1000);
  const make = async (claims = {}, header = {}) => {
    const part = (value: object) => base64url(utf8(JSON.stringify(value)));
    const text = `${part({ alg: "ES256", kid: "k1", typ: "at+jwt", ...header })}.${part({ iss: "https://p.test", aud: ["product:duo"], sub: "u1", scope: "openid", exp: now + 60, ...claims })}`;
    const signature = await webcrypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, pair.privateKey, utf8(text));
    return `${text}.${base64url(new Uint8Array(signature))}`;
  };
  const good = await make();
  assert.equal((await verifier.verify(good, "openid")).sub, "u1");
  await verifier.verify(good);
  assert.equal(loads, 1);
  await assert.rejects(verifier.verify(good, "admin"), /scope/);
  await assert.rejects(verifier.verify(await make({ aud: ["product:academy"] })), /another product/);
  await assert.rejects(verifier.verify(await make({ iss: "https://evil.test" })), /issuer/);
  await assert.rejects(verifier.verify(await make({ exp: now - 60 })), /expired/);
  await assert.rejects(verifier.verify(await make({}, { alg: "none" })), /not a Wanger/);
  await assert.rejects(verifier.verify(await make({}, { kid: "k2" })), /unknown signing key/);
  await assert.rejects(verifier.verify(good.slice(0, -4) + "AAAA"), /signature/);
});

const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

test("browser sign-in", async () => {
  const storage = new Map<string, string>();
  Object.assign(globalThis, {
    sessionStorage: {
      getItem: (k: string) => storage.get(k) ?? null,
      setItem: (k: string, v: string) => storage.set(k, v),
      removeItem: (k: string) => storage.delete(k),
    },
  });
  const forms: URLSearchParams[] = [];
  globalThis.fetch = (async (_: string, init: RequestInit) => {
    forms.push(init.body as URLSearchParams);
    return Response.json({ access_token: `a${forms.length}`, refresh_token: `r${forms.length}`, expires_in: forms.length === 1 ? 1 : 600 });
  }) as typeof fetch;
  const auth = new WangerAuth({ issuer: "https://p.test", clientId: "c", redirectUri: "https://app.test/callback" });
  const url = new URL(await auth.loginUrl("//evil.test"));
  await assert.rejects(auth.handleCallback("?code=x&state=forged"), /not started here/);
  const again = new URL(await auth.loginUrl("//evil.test"));
  assert.notEqual(url.searchParams.get("state"), again.searchParams.get("state"));
  assert.equal(await auth.handleCallback(`?code=x&state=${again.searchParams.get("state")}`), "/", "no open redirect");
  assert.deepEqual(await Promise.all([auth.token(), auth.token(), auth.token()]), ["a2", "a2", "a2"]);
  assert.equal(forms.length, 2, "parallel callers share one refresh");
  assert.equal(forms[1]!.get("refresh_token"), "r1");
  assert.equal(storage.size, 0, "nothing stays in storage");
});

test("flags are kept for a minute and survive an outage", async (context) => {
  context.mock.timers.enable({ apis: ["Date"], now: 1_000_000 });
  const answer = { status: 200, body: { flags: { new_menu: true }, settings: { limit: 3 } } };
  const away = { status: 400, body: refusal("x") };
  const { seen, client } = platform(answer, away, away, answer);
  const both = await Promise.all([client.flag("new_menu", "u1"), client.flag("unknown", "u1", true)]);
  assert.deepEqual(both, [true, false]);
  assert.deepEqual(seen.map((s) => s.url), ["https://p.test/v1/config?user_id=u1"]);
  context.mock.timers.tick(61_000);
  assert.equal(await client.flag("new_menu", "u1"), true, "the last answer counts while the platform is away");
  assert.equal(await client.flag("new_menu", "u1"), true);
  assert.equal(seen.length, 2);
  assert.equal(await client.flag("new_menu", "u2", true), true, "the default when there was never an answer");
  assert.equal(await client.setting("limit", 9), 3);
});
