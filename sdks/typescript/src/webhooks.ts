import { utf8 } from "./crypto.js";

export interface WebhookEvent<T = Record<string, unknown>> {
  id: string;
  type: string;
  product: string;
  created_at: string;
  data: T;
}

/**
 * Checks the `Wanger-Signature` header and returns the event. Pass the raw body, not parsed JSON.
 * Deliveries can repeat: remember `event.id` and skip the ones you have handled.
 */
export async function verifyWebhook<T = Record<string, unknown>>(
  rawBody: string,
  signatureHeader: string | null | undefined,
  secret: string,
  toleranceSeconds = 300,
): Promise<WebhookEvent<T>> {
  const parts = new Map((signatureHeader ?? "").split(",").map((part) => part.trim().split("=", 2) as [string, string]));
  const timestamp = Number(parts.get("t"));
  const signature = parts.get("v1") ?? "";
  if (!Number.isInteger(timestamp) || !/^[0-9a-f]{64}$/.test(signature)) throw new Error("webhook signature is missing");
  if (Math.abs(Date.now() / 1000 - timestamp) > toleranceSeconds) throw new Error("webhook is too old");
  const key = await crypto.subtle.importKey("raw", utf8(secret), { name: "HMAC", hash: "SHA-256" }, false, ["verify"]);
  const bytes = Uint8Array.from(signature.match(/../g) ?? [], (pair) => parseInt(pair, 16));
  // `verify` compares in constant time.
  if (!(await crypto.subtle.verify("HMAC", key, bytes, utf8(`${timestamp}.${rawBody}`)))) {
    throw new Error("webhook signature is wrong");
  }
  return JSON.parse(rawBody) as WebhookEvent<T>;
}
