# 1. Ecosystem audit

Date: 2026-12-25. Every repository was cloned and read; none was changed. Labels: `VERIFIED` read in code or
configuration, or run by the auditor; `PARTIALLY VERIFIED` some evidence is missing; `ASSUMPTION`; `RECOMMENDATION`;
`BLOCKED` needs something the auditor did not have.

This repository is public, so weaknesses of live products are named here only by subject. The details went to the owner
privately.

## Limits of this audit

- The product repositories were read at their newest commit. Their git history and most side branches were not read.
- Test counts are counts of files. The products' own test suites were **not** run.
- GitHub settings, traffic, store accounts and hosting dashboards could not be seen (`BLOCKED`).
- `imkiimiw/Mavemi` and `Ailinshirafkan/Stillborn` are visible to this account but belong to others: not inspected.

## Inventory (`VERIFIED`)

All are public. "Tests" is the number of test files.

| Repository | Commit | What it is | Stack | Users and access | Data | Tests / CI | State |
|---|---|---|---|---|---|---|---|
| wanger-architect | 3868b6f | Architecture assistant for students and offices | FastAPI, React, aiogram | Google, Telegram; rotating sessions; roles user/admin | PostgreSQL (15 migrations), Redis | 39 / wide CI with CodeQL, load test, audit | Free staging on Render |
| Wanger-academy-engine | d01c683 | Local-first course production | FastAPI, CLI | Own accounts (scrypt), workspace roles | SQLite | 40 / yes | Runs on the user's computer |
| wanger_couples | eb7c8e3 | Couples bot and Mini App | python-telegram-bot, static JS | Telegram | Supabase | none on `main` | Live on Cloudflare Pages |
| wanger-medtrack | d226b53 | Medication tracking | React, iOS | Supabase Auth (Google), row-level security, caregivers | Supabase (25 SQL files) | yes, with RLS tests | Live on GitHub Pages |
| Neo-DUO-game | c97f715 | Two-player games (ARAZ DUO) | React PWA | none; local profiles | localStorage | 78 / yes | Live on GitHub Pages |
| Wanger-bot | 2b7ae02 | About 13 Telegram bots, and **Wanger Hub** | tgcloud JavaScript; FastAPI for the Hub | Telegram ids | tgcloud storage; PostgreSQL and Redis for the Hub | 350 / 19 workflows | Bots live (`PARTIALLY VERIFIED`), Hub not deployed |
| public-bot-wanger | ecc2aab | Six news bots | Python, SQLAlchemy | Owner ids, API token | PostgreSQL | 193 / yes | GitHub Actions and a small server |
| Wanger-sec | 00fc16a | GroupGuard, moderation userbot | Telethon | One owner id | Telegram and local files | 40 / gitleaks, pip-audit | Render |
| wanger-overthinkers | c9a6b30 | Planned product | documents only | plans to use Wanger identity | none | none | Planning |
| spelling | 6830e6d | Spelling practice | vanilla JS PWA | Firebase Google | Firestore with rules | none seen | Not Wanger-branded |
| python-beginner-toolkit | 8c5eb87 | Teaching package | Python | none | none | yes | Outside the ecosystem |
| wanger-platform | b8a4c51 | This repository | README only when the audit began | none | none | none | New |

`Two-player-game-araz` redirects to `Neo-DUO-game`; it is one repository.

## What already exists and is worth reusing

| Capability | Best version | Verdict |
|---|---|---|
| Rotating refresh tokens with reuse detection | Architect | Design reused in Wanger ID |
| Entitlements, idempotent usage, service identities | Wanger Hub | Direct ancestor of Connect and Billing |
| Append-only audit | Architect, Hub | Reused, enforced by a trigger |
| Credits as a ledger | Academy | Reused, with expiry and refunds |
| Web push without a vendor | MedTrack | Same standard, own implementation |
| `OnlinePlatformPort` contract | ARAZ DUO | The place where the SDK plugs in |

## Problems

| # | Finding | Evidence | Effect |
|---|---|---|---|
| P1 | At least four separate account and session systems | Architect, Academy, MedTrack, Couples, Hub, spelling | One person has many accounts; each system is a separate risk |
| P2 | Three plan systems with different names | Architect: free/student/professional/studio. Academy: free/pro/team. Hub: FREE/PLUS/… | One subscription for everything is not possible today |
| P3 | Usage limits built three times, notifications three times or more, audit four times, heartbeats three times | same repositories | Every fix is needed several times |
| P4 | Six news bots share copied code, including the same nine tables | public-bot-wanger | Fixes drift apart |
| P5 | Wanger Hub and this Platform have the same purpose | Wanger-bot `mother_bot/hub` | Two centres would be worse than none: see decision D1 |
| P6 | The live database of Couples differs from the schema on `main` | read-only comparison | A deployment from `main` could break the product |
| P7 | Access control of Couples needs a review before anything else, because the data is intimate | privately reported | Highest priority of all products |
| P8 | Default branches are unprotected where this could be seen | wanger-platform; others `BLOCKED` | One mistaken push reaches production |
| P9 | Many stale branches (45, 72, 103) | Architect, Academy, DUO | Unclear which work counts |

**Secrets.** Two scans of the current files (own patterns, then gitleaks 8.28) reported 16 places. All were read: test
values, a sentence, a placeholder and a public Firebase web key. **No real secret was found in the current files.** The
history was not scanned (`BLOCKED` by the shallow copies): run `gitleaks git` in each repository.

## Hosting that is already used (`VERIFIED`)

- Supabase: free plan, both free projects are taken (Couples, MedTrack). There is no room for the Platform, and MedTrack's
  ADR-0002 forbids sharing its backend.
- Cloudflare: one Pages project, no Workers, no domain.
- Render: a free staging blueprint for Architect.
