import { randomToken } from "./crypto.js";
import { request, type Transport } from "./http.js";
import type { components } from "./schema.js";

type Schemas = components["schemas"];
export type Entitlement = Schemas["EntitlementOut"];
export type CreditResult = Schemas["CreditResult"];
export type ServiceUser = Schemas["ServiceUser"];
export type Config = Schemas["ConfigOut"];
type Values = Record<string, string | number>;

const CONFIG_SECONDS = 60;
const CONFIG_USERS = 5_000;

/** For a product's server or bot. Keep the API key on the server; it must never reach a browser. */
export class WangerPlatform {
  constructor(private readonly transport: Transport) {}

  readonly users = {
    /** Register a Telegram user of this product, or find them again. */
    fromTelegram: (user: { telegram_user_id: number; display_name?: string; locale?: "fa" | "en" }) =>
      this.#send<ServiceUser>("POST", "/v1/users/telegram", user, true),
    /** Join a Telegram user with an existing Wanger ID, with the code from their account page. */
    linkTelegram: (telegram_user_id: number, code: string) =>
      this.#send<ServiceUser>("POST", "/v1/users/telegram/link", { telegram_user_id, code }),
    get: (userId: string) => this.#send<ServiceUser>("GET", `/v1/users/${encodeURIComponent(userId)}`),
  };

  readonly #config = new Map<string, { value?: Config; until: number; loading?: Promise<void> }>();

  /** The product's flags and settings as they are now. Without a user, only features released to everybody are on. */
  config(userId?: string) {
    return this.#send<Config>("GET", `/v1/config${userId ? `?user_id=${encodeURIComponent(userId)}` : ""}`);
  }

  /**
   * Is a feature on for this user? Asks the platform at most once a minute per user. While the platform is away the
   * last answer counts, or `fallback` if there is none; this never throws.
   */
  async flag(key: string, userId?: string, fallback = false): Promise<boolean> {
    const config = await this.#cachedConfig(userId);
    // A flag that does not exist is off, but only the platform can say so.
    return config ? (config.flags[key] ?? false) : fallback;
  }

  async setting<T>(key: string, fallback: T): Promise<T> {
    const settings = (await this.#cachedConfig())?.settings ?? {};
    return Object.hasOwn(settings, key) ? (settings[key] as T) : fallback;
  }

  async #cachedConfig(userId?: string): Promise<Config | undefined> {
    const id = userId ?? "";
    let kept = this.#config.get(id);
    if (!kept) {
      if (this.#config.size >= CONFIG_USERS) this.#config.delete(this.#config.keys().next().value!);
      this.#config.set(id, (kept = { until: 0 }));
    }
    const entry = kept;
    if (Date.now() >= entry.until) {
      entry.loading ??= this.config(userId)
        .then((value) => void (entry.value = value), () => undefined)
        .finally(() => {
          // After a failure too: an outage must not make every call wait.
          entry.until = Date.now() + CONFIG_SECONDS * 1000;
          entry.loading = undefined;
        });
      await entry.loading;
    }
    return entry.value;
  }

  readonly entitlements = {
    check: (user_id: string, feature: string, quantity = 1) =>
      this.#send<Entitlement>("POST", "/v1/entitlements/check", { user_id, feature, quantity }, true),
    list: (userId: string) =>
      this.#send<Entitlement[]>("GET", `/v1/users/${encodeURIComponent(userId)}/entitlements`),
  };

  /** Checks a quota and counts against it. Throws `quota_exceeded` or `not_in_plan`. */
  recordUsage(user_id: string, feature: string, quantity = 1, idempotency_key = randomToken()) {
    return this.#send<Entitlement>("POST", "/v1/usage", { user_id, feature, quantity, idempotency_key }, true);
  }

  readonly credits = {
    balance: (userId: string) =>
      this.#send<{ balance: number }>("GET", `/v1/users/${encodeURIComponent(userId)}/credits`),
    consume: (user_id: string, amount: number, feature: string, idempotency_key = randomToken()) =>
      this.#send<CreditResult>("POST", "/v1/credits/consume", { user_id, amount, feature, idempotency_key }, true),
    refund: (transaction_id: string, amount?: number, idempotency_key = `refund:${transaction_id}`) =>
      this.#send<CreditResult>("POST", "/v1/credits/refund", { transaction_id, amount, idempotency_key }, true),
    /** Spend, do the work, and give the credits back if the work fails. */
    spend: async <T>(userId: string, amount: number, feature: string, work: () => Promise<T>): Promise<T> => {
      const spent = await this.credits.consume(userId, amount, feature);
      try {
        return await work();
      } catch (error) {
        await this.credits.refund(spent.transaction_id);
        throw error;
      }
    },
  };

  readonly notifications = {
    define: (key: string, event: Schemas["EventTypeIn"]) =>
      this.#send<Schemas["EventTypeOut"]>("PUT", `/v1/notification-events/${encodeURIComponent(key)}`, event),
    send: (message: { user_id: string; event: string; values?: Values; link?: string; send_at?: string; idempotency_key?: string }) =>
      this.#send<Schemas["SentOut"]>("POST", "/v1/notifications", { idempotency_key: randomToken(), ...message }, true),
    cancel: (id: string) => this.#send<void>("DELETE", `/v1/notifications/${encodeURIComponent(id)}`),
  };

  /** Send an `id` with each event to make repeats harmless. */
  track(events: Schemas["Batch"]["events"]) {
    const batch = events.map((event) => ({ id: crypto.randomUUID(), ...event }));
    return this.#send<Schemas["IngestResult"]>("POST", "/v1/analytics/events", { events: batch }, true);
  }

  publish(type: string, data: Record<string, unknown> = {}) {
    return this.#send<{ event_id: string }>("POST", "/v1/events", { type, data });
  }

  heartbeat(component: string) {
    return this.#send<void>("POST", `/v1/heartbeats/${encodeURIComponent(component)}`, undefined, true);
  }

  reportCost(cost: Schemas["CostIn"]) {
    return this.#send<void>("PUT", "/v1/costs", cost);
  }

  #send<T>(method: string, path: string, body?: unknown, repeatable?: boolean): Promise<T> {
    return request<T>(this.transport, method, path, { body, repeatable });
  }
}
