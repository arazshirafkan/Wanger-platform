# 3. System architecture

```mermaid
flowchart LR
  subgraph Products
    A[Architect] & C[Academy] & D[ARAZ DUO] & B[Bots] & M[MedTrack] & Q[Couples]
  end
  U((User)) -->|browser| DB[Dashboard<br/>Cloudflare Pages]
  U -->|sign in| API
  DB -->|HTTPS, user token| API
  Products -->|SDK: API key or user token| API
  API[Wanger Platform<br/>one process on Render<br/>API + worker] --> PG[(PostgreSQL<br/>Neon, 9 schemas)]
  API -->|signed webhooks| Products
  API --> G[Google] & E[Mail provider] & T[Telegram] & W[Browser push services]
```

## Modules

```mermaid
flowchart BT
  core[core: db, jobs, tokens, errors, audit, lifecycle]
  identity --> core
  connect --> identity
  billing & notifications & support & status & analytics & developer --> connect
```

An arrow means "may import the public interface of". A test reads the source and fails on any other import, and on any
foreign key between schemas.

| Module | Owns | Main operations | Security controls | Measure of success |
|---|---|---|---|---|
| identity | users, sessions, clients, tokens, roles, consent | OIDC endpoints, `/v1/me/*`, `/v1/users/telegram*`, `/v1/admin/users*` | Argon2id, PKCE, rotation with reuse detection, throttling, exact redirect addresses | share of sign-ins that succeed; products without own passwords |
| connect | products, keys, webhooks, usage | `/v1/admin/products*`, `/v1/webhook-*`, `/v1/events` | hashed keys, scopes, HMAC signatures, no requests to private networks | deliveries within a minute |
| billing | plans, limits, ledger, promotions | `/v1/entitlements/check`, `/v1/usage`, `/v1/credits/*` | row locks, idempotency, append-only ledger, reason for each manual change | ledger sum equals balances, always |
| notifications | events, templates, inbox, preferences, deliveries | `/v1/notifications`, `/v1/me/notifications*` | templates only, hidden text for sensitive products, marketing by consent | delivered / sent; failures seen by staff |
| support | tickets, messages, files | `/v1/me/tickets*`, `/v1/admin/tickets*` | internal notes in a separate type, files checked by content and always downloaded | time to first answer |
| status | components, checks, incidents | `/v1/status`, `/status`, `/v1/heartbeats/*` | public page has names and states only | outages found by us, not by users |
| analytics | declared events, daily counts | `/v1/analytics/*` | consent, pseudonyms, groups under 5 hidden | products that report; no personal text |
| developer | accounts, applications, SDK list | `/v1/developer/*` | sandbox, review, small scope set | time from registration to first call |

The full list is in `contracts/openapi.json` (149 operations) and at `/docs`. Tests per module are in
[9](09-testing-strategy.md).

## Sign-in to a product

```mermaid
sequenceDiagram
  participant P as Product
  participant W as Wanger ID
  P->>W: /oauth/authorize (PKCE challenge, state)
  W->>W: sign in with Google or password
  W-->>P: code
  P->>W: /oauth/token (code, verifier)
  W-->>P: access token (10 min), refresh token
  Note over P: verifies the token with the cached public key, no call
  P->>W: refresh, the old refresh token dies
  Note over W: an old refresh token seen again ends the whole family
```

Telegram bots cannot redirect. They call `POST /v1/users/telegram`; the person can later send a code from the account
page to the bot, and both profiles become one.

## Spending credits

```mermaid
sequenceDiagram
  participant P as Product
  participant B as Billing
  P->>B: consume(user, 2, key)
  B->>B: lock the account, take the earliest lots, write the ledger
  B-->>P: transaction id
  P->>P: AI work
  alt work failed
    P->>B: refund(transaction)
  end
```

## When something fails

| Part down | Effect on products | Class |
|---|---|---|
| Platform API | Signed-in users continue up to 10 minutes on verified tokens; new sign-ins wait | **critical** |
| Billing check | Product decides: refuse paid AI work, allow free features. The SDK reports the error and does not guess | **critical** for AI cost, else optional |
| Notifications, analytics, status, support | Product must ignore the error and continue | **optional** |
| Mail, Telegram, push provider | Jobs retry with growing pauses; the inbox still works | optional |
| Google | Password sign-in works; staff cannot sign in | partly critical |
| Database | `/healthz` stays up, `/readyz` fails, writes are refused, nothing is half-done | **critical** |

One module's failing jobs do not stop the others: jobs run separately, up to four at once, and give up after a fixed
number of attempts.

## Operating model

One process serves the API and runs the worker. It sleeps until the next due job, so a serverless database can sleep too.
Logs are JSON lines with a request id, which every error answer also carries. Secrets are removed from logs.
There is no metrics server; the dashboard shows usage, failures and queue results. `RECOMMENDATION`: add an external
uptime check, because a sleeping service cannot watch itself.
