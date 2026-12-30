/** Sign-in with Wanger ID for browser applications (authorization code with PKCE). */
import { base64url, randomToken, sha256 } from "./crypto.js";

export interface AuthOptions {
  issuer: string;
  clientId: string;
  redirectUri: string;
  scope?: string;
}

interface Tokens {
  access_token: string;
  refresh_token?: string;
  id_token?: string;
  expires_in: number;
}

const KEPT = "wanger.auth";

/**
 * Tokens live in memory only: a script that is injected later finds nothing in storage. After a reload, `login()`
 * returns without a question while the Wanger session is alive.
 */
export class WangerAuth {
  #tokens?: Tokens;
  #expiresAt = 0;
  #refreshing?: Promise<string>;

  constructor(private readonly options: AuthOptions) {}

  get signedIn(): boolean {
    return this.#tokens !== undefined;
  }

  async loginUrl(returnTo: string, extra: Record<string, string> = {}): Promise<string> {
    const verifier = randomToken();
    const state = randomToken();
    sessionStorage.setItem(KEPT, JSON.stringify({ verifier, state, returnTo }));
    const query = new URLSearchParams({
      client_id: this.options.clientId,
      redirect_uri: this.options.redirectUri,
      response_type: "code",
      scope: this.options.scope ?? "openid profile email offline_access",
      state,
      code_challenge: base64url(await sha256(verifier)),
      code_challenge_method: "S256",
      ...extra,
    });
    return `${this.options.issuer}/oauth/authorize?${query}`;
  }

  async login(returnTo = location.pathname + location.search): Promise<void> {
    location.assign(await this.loginUrl(returnTo));
  }

  /** Call on the redirect page. Returns the path to continue to. */
  async handleCallback(search = location.search): Promise<string> {
    const answer = new URLSearchParams(search);
    const kept = JSON.parse(sessionStorage.getItem(KEPT) ?? "null") as { verifier: string; state: string; returnTo: string } | null;
    sessionStorage.removeItem(KEPT);
    if (!kept || answer.get("state") !== kept.state) throw new Error("this sign-in was not started here");
    if (answer.get("iss") && answer.get("iss") !== this.options.issuer) throw new Error("wrong issuer");
    const code = answer.get("code");
    if (!code) throw new Error(answer.get("error_description") ?? answer.get("error") ?? "sign-in failed");
    await this.#exchange({ grant_type: "authorization_code", code, redirect_uri: this.options.redirectUri, code_verifier: kept.verifier });
    return /^\/(?![/\\])/.test(kept.returnTo) ? kept.returnTo : "/";
  }

  /** A valid access token, refreshed when it is about to expire. Parallel callers share one refresh. */
  async token(): Promise<string> {
    if (!this.#tokens) throw new Error("not signed in");
    if (Date.now() < this.#expiresAt - 30_000) return this.#tokens.access_token;
    const refresh_token = this.#tokens.refresh_token;
    if (!refresh_token) throw new Error("the session has expired");
    this.#refreshing ??= this.#exchange({ grant_type: "refresh_token", refresh_token }).finally(() => {
      this.#refreshing = undefined;
    });
    return this.#refreshing;
  }

  logoutUrl(returnTo: string): string {
    const query = new URLSearchParams({ post_logout_redirect_uri: returnTo });
    if (this.#tokens?.id_token) query.set("id_token_hint", this.#tokens.id_token);
    this.#tokens = undefined;
    return `${this.options.issuer}/oauth/logout?${query}`;
  }

  async #exchange(form: Record<string, string>): Promise<string> {
    const response = await fetch(`${this.options.issuer}/oauth/token`, {
      method: "POST",
      body: new URLSearchParams({ client_id: this.options.clientId, ...form }),
    });
    if (!response.ok) {
      if (response.status === 400 || response.status === 401) this.#tokens = undefined;
      throw new Error(`sign-in was refused (HTTP ${response.status})`);
    }
    const tokens = (await response.json()) as Tokens;
    this.#tokens = { ...this.#tokens, ...tokens };
    this.#expiresAt = Date.now() + tokens.expires_in * 1000;
    return tokens.access_token;
  }
}
