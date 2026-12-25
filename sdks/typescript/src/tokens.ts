import { fromBase64url, utf8 } from "./crypto.js";

export interface AccessTokenClaims {
  sub: string;
  sid?: string;
  scope: string;
  aud: string[];
  iss: string;
  exp: number;
  iat: number;
  client_id?: string;
}

interface Key extends JsonWebKey {
  kid: string;
}

/**
 * Verifies Wanger ID access tokens without calling the platform, so sign-in keeps working while it is down.
 * A session that ended is noticed when its token expires (10 minutes at most).
 */
export class TokenVerifier {
  #keys = new Map<string, CryptoKey>();
  #loadedAt = 0;

  constructor(
    private readonly options: { issuer: string; product: string; fetch?: typeof fetch },
  ) {}

  async verify(token: string, requiredScope?: string): Promise<AccessTokenClaims> {
    const [head, body, signature, ...rest] = token.split(".");
    if (!head || !body || !signature || rest.length) throw new Error("not a token");
    const decode = (part: string) => JSON.parse(new TextDecoder().decode(fromBase64url(part)));
    const header = decode(head) as { alg: string; kid: string; typ?: string };
    if (header.alg !== "ES256" || header.typ !== "at+jwt") throw new Error("not a Wanger access token");
    const key = await this.#key(header.kid);
    const valid = await crypto.subtle.verify(
      { name: "ECDSA", hash: "SHA-256" },
      key,
      fromBase64url(signature),
      utf8(`${head}.${body}`),
    );
    if (!valid) throw new Error("the signature is wrong");
    const claims = decode(body) as AccessTokenClaims;
    const now = Date.now() / 1000;
    if (claims.iss !== this.options.issuer) throw new Error("wrong issuer");
    if (![claims.aud].flat().includes(`product:${this.options.product}`)) throw new Error("the token is for another product");
    if (claims.exp <= now - 5) throw new Error("the token has expired");
    if (requiredScope && !claims.scope.split(" ").includes(requiredScope)) throw new Error(`missing scope ${requiredScope}`);
    return claims;
  }

  async #key(kid: string): Promise<CryptoKey> {
    const known = this.#keys.get(kid);
    // Unknown key ids reload at most once a minute, so forged tokens cannot make us hammer the platform.
    if (known || Date.now() - this.#loadedAt < 60_000) {
      if (known) return known;
      throw new Error("unknown signing key");
    }
    this.#loadedAt = Date.now();
    const response = await (this.options.fetch ?? fetch)(`${this.options.issuer}/.well-known/jwks.json`);
    if (!response.ok) {
      this.#loadedAt = 0;
      throw new Error(`cannot load the signing keys (HTTP ${response.status})`);
    }
    for (const jwk of ((await response.json()) as { keys: Key[] }).keys) {
      this.#keys.set(jwk.kid, await crypto.subtle.importKey("jwk", jwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]));
    }
    const loaded = this.#keys.get(kid);
    if (!loaded) throw new Error("unknown signing key");
    return loaded;
  }
}
