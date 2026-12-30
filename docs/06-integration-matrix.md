# 6. Integration matrix

What each product would use. Nothing is integrated yet, and no product was changed. Everything below the first table's
"today" is a `RECOMMENDATION`. **●** useful soon, **○** later or optional, **–** not useful or not allowed.

| Product | Wanger ID | Billing | Connect | Notifications | Support | Status | Analytics | Developer |
|---|---|---|---|---|---|---|---|---|
| Architect | ● | ● | ● | ● | ● | ● | ● | ○ |
| Academy | ○ | ● | ● | ○ | ● | – | ○ | ○ |
| ARAZ DUO | ● | ○ | ○ | ○ | ● | ● | ● | – |
| Telegram bots (Wanger-bot) | ● | ● | ● | ○ | ● | ● | ● | – |
| Wanger Hub | replaced by the Platform (D1) | ← | ← | ← | – | ← | ← | – |
| News bots (public-bot-wanger) | ○ | – | ● | – | ○ | ● | ○ | – |
| MedTrack | – (its ADR-0002) | – | ○ | – | ● | ● | – | – |
| Couples | ○ after repair | ○ | ○ | ○ neutral text only | ● | ● | – | – |
| Wanger-sec | – | – | ○ | – | – | ● | – | – |
| Overthinkers | ● from the start | ● | ● | ● | ● | ● | ● | – |
| spelling | ○ | – | – | – | ○ | – | – | – |
| python-beginner-toolkit | – | – | – | – | – | – | – | – |

## Per product

| | Architect | Academy | ARAZ DUO |
|---|---|---|---|
| Sign-in today | Google, Telegram Mini App | own accounts, scrypt | none |
| Users | own table, UUID | own table, workspaces | local profiles |
| Permissions | user, admin | owner, admin, editor, viewer; per workspace | none |
| Database | PostgreSQL, Redis | SQLite on the user's computer | browser storage |
| API | REST `/api/v1`, `{"error":{code,message}}` | local HTTP and CLI | none; `OnlinePlatformPort` |
| Plans and usage | 4 plans, AI budget and quota | 3 plans, credit ledger | designed, not built |
| Notifications | Telegram | none seen | none |
| Analytics | consented totals | local | none |
| Needed change | accept Wanger tokens next to its own sessions; column `wanger_user_id`; replace the plan table by checks | optional "connect account"; work offline with the last known plan; report spending later | implement the port with the TypeScript SDK; guest stays the default |
| Migration risk | two accounts for one e-mail: link only after a verified sign-in | an offline product must never be locked by the Platform | none, purely additional |
| Effort | medium | high | medium |
| Phase | 5 | 7 | 6 |

| | Telegram bots | News bots | MedTrack |
|---|---|---|---|
| Sign-in today | Telegram user id | owner ids, bearer token | Supabase Auth, Google PKCE |
| Users | per bot | almost none | `auth.uid()`, caregivers |
| Permissions | owner per bot | owner, admin from environment | row-level security |
| Database | tgcloud storage | PostgreSQL per bot | Supabase |
| API | none; cannot be called from outside | dashboards; `MOTHER_URL` hook | Supabase API |
| Plans and usage | designed in the Hub | none | none |
| Notifications | the bot itself | the channel is the product | web push, native alarms |
| Analytics | counters | own statistics | none; must stay so |
| Needed change | small client in `core/` that calls the API with `fetch`; one key per bot | heartbeat and usage at the existing hook | support link and a status check, nothing with health data |
| Migration risk | no secret store: a leaked key must be able to do little; 3 s of CPU, no `AbortController` (the SDK works without it) | none | medical reminders must **never** depend on the Platform |
| Effort | medium, then repeated per bot | low | low |
| Phase | 4 | 4 | 8 |

| | Couples | Wanger-sec | Overthinkers | spelling |
|---|---|---|---|---|
| Sign-in today | Telegram; live version differs from `main` | one owner | none, documents only | Firebase Google |
| Users | per couple | none | planned: Wanger identity | Firebase |
| Permissions | the couple | owner | planned | own document only |
| Database | Supabase | files, Telegram | none | Firestore |
| API | database functions | `/health` | none | none |
| Plans and usage | none | none | planned: shared billing | none |
| Notifications | Telegram | Telegram | planned | none |
| Analytics | none; must stay so | none | planned | none |
| Needed change | first repair access and bring `main` and live together | status check on `/health` | build on the SDK, no accounts of its own | none now |
| Migration risk | intimate data: consent and neutral messages | none | depends on the Platform's quality from day one | an extra account for children: legal question |
| Effort | high | very low | low | medium |
| Phase | 8 | 4 | with its first release | not planned |

## How users move (applies to Architect, Academy, Couples)

1. Add the new sign-in next to the old one. Nobody has to do anything.
2. After a verified Wanger sign-in with the same **verified** e-mail or a Telegram code, store the link. Never link by an
   unverified address.
3. Import plans once, by script, with a report of differences; the old table becomes read-only.
4. When fewer than an agreed share of sign-ins use the old way for a month, switch it off. Until then the way back is one
   setting.

Plan names: Architect's five names are used, because Architect has the most users of plans (`ASSUMPTION`). Proposed
mapping, to be confirmed (D2): Academy `pro` → `professional`, `team` → `studio`; Hub `PLUS` → `student`.

## Smallest integration (Python)

```python
from wanger_sdk import TokenVerifier, WangerPlatform

verifier = TokenVerifier("https://id.example.com", product="architect")
wanger = WangerPlatform("https://id.example.com", api_key)

claims = verifier.verify(token)                    # offline
with wanger.spend(claims["sub"], 2, "ai_render"):  # returned if the block fails
    render()
```
