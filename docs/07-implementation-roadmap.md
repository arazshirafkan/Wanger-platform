# 7. Implementation roadmap

**Who**: *C* a coding agent or developer, *O* only the owner, *L* a lawyer. No durations are given, because the pace of
the owner's decisions sets them.

| Phase | Goal | State |
|---|---|---|
| 0 Foundation | Repository, CI, container, database, queue | built |
| 1 Wanger ID | Accounts and OpenID Connect | built |
| 2 Connect and Billing core | Keys, plans, credits | built |
| 3 Services and dashboard | Notifications, support, status, analytics, developer, web app | built |
| **3b Going live** | A running service on free plans | **blocked: owner's accounts** |
| 4 Pilot: bots | First real product traffic | next |
| 5 Architect | First product with web sign-in and AI credits | planned |
| 6 ARAZ DUO | Optional account in a game | planned |
| 7 Academy | Connected but still local-first | planned |
| 8 Sensitive products | Support and status for MedTrack and Couples | planned |
| 9 Stronger accounts | Second factor, passkeys | interface only |
| 10 Outside developers and payments | Opening up | planned |

## Phases 0–3 (built)

| | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| Depends on | – | 0 | 1 | 2 |
| Database | `core` | `identity` | `connect`, `billing` | `notifications`, `support`, `status`, `analytics`, `developer` |
| Endpoints | health, tick | `/oauth/*`, `/v1/me/*`, admin users | keys, webhooks, entitlements, usage, credits, plans | the rest of 149 operations |
| Security | secret checks, headers, log filter | see [5](05-security-assessment.md) | scopes, row locks, append-only | consent, neutral text, file checks |
| Tests | `test_core`, `test_operations` | `test_identity*` | `test_connect`, `test_billing` | one file per module, browser journey |
| Done means | CI green | a second product cannot see the first one's users | ledger equals balances under parallel load | the journey in a real browser passes |
| Rollback | – | – | – | – (not deployed) |

CI itself has not run yet: its commands were run by hand, one by one.

## 3b Going live

- **Depends on** decisions D1–D5. **Tasks** *O*: accounts, secrets, sign-in client, branch protection. *C*: check after
  deployment, first backup and restore, correct what the real host shows.
- **Tests**: the list in [DEPLOYMENT](DEPLOYMENT.md), a load test on the host, one week without errors.
- **Done**: owner signs in, a stranger can register, a backup was restored. **Rollback**: switch off; nobody depends on it.
- **Risk**: slow first request after sleep; free limits.

## 4 Pilot: one bot, then the others

- **Depends on** 3b. **Tasks** *C*: small client in `Wanger-bot/core`, `users/telegram`, limits, heartbeat. Then the
  news bots' hook and Wanger-sec's health check. *O*: approve changes in those repositories; decide the Hub's fate.
- **Database**: none here; the bot stores `wanger_user_id`. **Endpoints**: existing ones.
- **Security**: one key per bot with the fewest scopes. **Tests**: the bot works with the Platform switched off.
- **Done**: two weeks in one bot, then the rest. **Rollback**: a setting in the bot. **Risk**: 3 s of CPU per call.

## 5 Architect

- **Depends on** 4 and D2, D3. **Tasks** *C*: token check, account linking, plan import with a report, credits around AI
  calls, support link. *O*: approve amounts.
- **Database** (Architect): `wanger_user_id`, later removal of plan tables. **Security**: link only verified addresses.
- **Tests**: both sign-ins, a failed AI call returns credits, Platform down. **Done**: new users come through Wanger ID,
  and no plan differs from the import report.
- **Rollback**: old sign-in stays on until the end of the phase. **Risk**: duplicate accounts.

## 6 ARAZ DUO

- **Tasks** *C*: SDK behind `OnlinePlatformPort`, guest by default. **Tests**: game fully works offline and without an
  account. **Rollback**: demo adapter. **Risk**: size of the download. **Depends on** 5.

## 7 Academy

- **Tasks** *C*: "connect account", last known plan with an end date, spending reported when online again.
- **Tests**: a week offline; the same spending reported twice counts once. **Rollback**: disconnect. **Risk**: users can
  change local data, so limits there are a convenience and not a control. **Depends on** 5.

## 8 Sensitive products

- **Depends on** the repair of Couples, *L* on privacy, and a decision on MedTrack's ADR-0002.
- **Tasks**: support link and status only. **Security**: product marked `sensitive`: no people in statistics, neutral
  messages. **Tests**: no health or relationship word leaves the product. **Rollback**: remove the link.

## 9 Stronger accounts

- **Tasks** *C*: TOTP with recovery codes, passkeys, then staff without Google. **Database**: `identity.factors`.
  **Endpoints**: `/v1/me/factors`. **Tests**: recovery, clock differences, replay. **Rollback**: factor optional.
  Also here: outside security review (*O*).

## 10 Outside developers and payments

- **Depends on** 9, *L* on terms, taxes and which provider may serve the owner's country.
- **Tasks**: a real `PaymentProvider`, published SDKs, public documentation, mobile push, AI help for support behind the
  existing interface. **Tests**: provider sandbox, repeated and reordered events. **Rollback**: switch the provider off;
  plans stay. **Risk**: legal more than technical.
