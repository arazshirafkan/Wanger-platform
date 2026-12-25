/** What the API answers when it refuses a request. Program against `code`; `message` may change. */
export class WangerError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly requestId: string,
    readonly details: Record<string, unknown> = {},
    /** Seconds to wait, when the API said so. */
    readonly retryAfter?: number,
  ) {
    super(message);
    this.name = "WangerError";
  }
}

export interface Transport {
  baseUrl: string;
  /** An API key, or a function that returns a fresh access token. */
  token: string | (() => string | Promise<string>);
  fetch?: typeof fetch;
  /** Extra attempts for requests that are safe to repeat. Default 2. */
  retries?: number;
  /** Per attempt. Ignored where the runtime has no AbortSignal.timeout. Default 10 000. */
  timeoutMs?: number;
}

export interface Call {
  query?: Record<string, string | number | boolean | undefined>;
  body?: unknown;
  form?: FormData;
  /** Set for writes that carry an idempotency key. GET, PUT and DELETE are always safe to repeat. */
  repeatable?: boolean;
}

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

async function toError(response: Response): Promise<WangerError> {
  const retryAfter = Number(response.headers.get("retry-after")) || undefined;
  try {
    const { error } = (await response.json()) as { error: { code: string; message: string; request_id: string; details?: Record<string, unknown> } };
    return new WangerError(response.status, error.code, error.message, error.request_id, error.details, retryAfter);
  } catch {
    // Something in front of the platform answered (a proxy, or a host that is waking up).
    return new WangerError(response.status, "bad_gateway", `HTTP ${response.status}`, "", {}, retryAfter);
  }
}

export async function request<T>(transport: Transport, method: string, path: string, call: Call = {}): Promise<T> {
  const url = new URL(transport.baseUrl.replace(/\/$/, "") + path);
  for (const [name, value] of Object.entries(call.query ?? {})) {
    if (value !== undefined) url.searchParams.set(name, String(value));
  }
  const send = transport.fetch ?? fetch;
  const repeatable = call.repeatable ?? (method === "GET" || method === "PUT" || method === "DELETE");
  const attempts = 1 + (repeatable ? (transport.retries ?? 2) : 0);

  for (let attempt = 1; ; attempt++) {
    let failure: unknown;
    try {
      const token = typeof transport.token === "string" ? transport.token : await transport.token();
      const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
      if (call.body !== undefined) headers["Content-Type"] = "application/json";
      const options: RequestInit = { method, headers };
      if (call.form) options.body = call.form;
      else if (call.body !== undefined) options.body = JSON.stringify(call.body);
      if (typeof AbortSignal !== "undefined" && "timeout" in AbortSignal) {
        options.signal = AbortSignal.timeout(transport.timeoutMs ?? 10_000);
      }
      const response = await send(url.toString(), options);
      if (response.ok) {
        if (response.status === 204) return undefined as T;
        const type = response.headers.get("content-type") ?? "";
        return (type.includes("json") ? await response.json() : await response.blob()) as T;
      }
      failure = await toError(response);
    } catch (error) {
      failure = error;
    }
    const temporary = !(failure instanceof WangerError) || failure.status >= 500;
    if (!temporary || attempt >= attempts) throw failure;
    await wait(300 * 2 ** (attempt - 1) * (0.5 + Math.random()));
  }
}
