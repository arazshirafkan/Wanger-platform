# 5. Security assessment

An assessment by the builder, not an audit. **No certification, outside review or penetration test exists.**

## What is protected, from whom

Assets: accounts and sessions, credits, signing key and root secret, support conversations, the fact that a person uses a
sensitive product. Attackers considered: strangers on the internet, a normal user, a malicious outside application, a
stolen product key, a careless or malicious staff member. Not covered: the hosting companies and Google themselves.

```mermaid
flowchart LR
  I((Internet)) -->|TLS| E[Render edge] --> A[API]
  A --> D[(Database)]
  A -->|only public addresses| W[Webhook targets]
  P[Product server] -->|scoped key| A
  S[Staff] -->|Google sign-in + role| A
```

## Threats and answers (STRIDE)

| Threat | Answer in the code | Checked by |
|---|---|---|
| Stolen password list | Argon2id, throttling per pair, account and network, same answer for unknown accounts | tests |
| Account hijack before registration | A verified Google sign-in removes an unproven password | test |
| Stolen refresh token | Rotation; reuse ends the family | test |
| Stolen code | PKCE S256, single use, exact redirect address | tests |
| Forged token | ES256 only, `typ`, issuer, audience per product, key ids | tests in backend and both SDKs |
| Form forgery | Token bound to a cookie, `Origin` check, `SameSite` | tests and real browser |
| Reading others' data | Membership checked on each call; strangers get 404 | tests |
| Forgotten check on a new endpoint | A test calls **every** operation without credentials, and every admin operation as a normal user | tests |
| Spending twice | Row locks and idempotency keys | concurrent tests |
| Rewriting history | Database triggers | test |
| Webhook to internal addresses | Resolved address must be public and is the one connected to; no redirects | tests |
| Forged webhook | HMAC with time stamp, five minutes tolerance | tests |
| Script injection | Escaped templates, no scripts on hosted pages, strict CSP on the dashboard | tests and real browser |
| Harmful attachment | Type judged by content, size limit, always a download | tests |
| Secrets in logs | Filter; configuration errors hide values | tests |
| Staff abuse | Reason required, audit log, last owner protected, roles per product | tests |
| Sensitive product revealed on a lock screen | Neutral text outside the inbox | test |

Staff can enter only after a Google sign-in when deployed. That moves the second factor to Google: **the owner must
require 2-step verification on staff accounts; the code cannot check it.**

## Privacy

Export and deletion cover every module; analytics and marketing need consent, and withdrawal erases raw events. IP
addresses are stored shortened (/24, /48). A privacy notice, terms, and a legal basis for sensitive products are **not
written**: that needs a lawyer.

## Risk register

| Risk | Probability | Impact | Severity | Mitigation | Verification method |
|---|---|---|---|---|---|
| A flaw in our own identity code | Medium | Critical | **High** | Small standard subset, tests, CodeQL | Outside review before paid users |
| The single database is lost | Low | Critical | **High** | Encrypted weekly backup, tested restore script | Restore drill each quarter |
| Signing key or root secret leaks | Low | Critical | **High** | Only in the host's settings; rotation without downtime | Rotation drill |
| Staff Google account taken over | Medium | High | **High** | 2-step verification, few owners, audit log | Quarterly role review |
| Couples: access model and drift from `main` | see private report | High | **High** | Repair before integration | Tests with two foreign accounts |
| One process: denial of service, slow Argon2 | Medium | Medium | Medium | Rate limits, hosting edge | Load test on the real host |
| Wrong visitor address behind the host | Medium | Medium | Medium | `WP_CLIENT_IP_HEADER` | Check after deployment |
| Free limits reached, writes stop | Medium | High | Medium | Retention, long worker pauses | Watch Neon usage weekly |
| Product key leaks from a bot platform without a secret store | Medium | Medium | Medium | One key per bot, few scopes, rotation | Usage per key in the dashboard |
| Vulnerable dependency | Medium | High | Medium | Lock files, pip-audit, npm audit, Dependabot | CI |
| CI action replaced by an attacker | Low | High | Medium | Read-only token; actions are pinned to **versions, not hashes** | Pin to hashes before CI gets any secret |
| Mail lands in spam or limit is reached | High | Medium | Medium | Daily budget keeps account mail first | Delivery overview |
| No second factor of our own | — | Medium | Medium | Interface planned, see roadmap phase 9 | — |
| Wrong retention period | Medium | Medium | Medium | Configurable | Lawyer |

## Checks that were run

| Check | Result |
|---|---|
| Backend tests with real PostgreSQL | 163 passed, 92 % of lines |
| pip-audit, npm audit (both packages) | no known weakness on 2026-12-25 |
| gitleaks on the files of this repository | nothing found |
| Container as a normal user, read-only, without capabilities | runs, stops cleanly |
| Start with a weak secret in production mode | refused |
| CodeQL, dynamic scan, penetration test | **not run** |

Found by these checks and fixed: hosted forms were unusable in real browsers because the referrer policy hid the form's
origin; migrations were missing from the installed package; configuration errors printed parts of secrets.
