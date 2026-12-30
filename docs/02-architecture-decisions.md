# 2. Architecture decisions

Status of all: **accepted by default** under the owner's instruction to build with free plans; each can be reopened.

## ADR-001 One modular monolith

**Decision.** One FastAPI process, one PostgreSQL database, ten modules (first eight), each with its own schema and a small public
interface. **Why.** One maintainer, free hosting with one sleeping process, no traffic that asks for more.
**Rejected.** Microservices (ten deployments, network failures between them), Kubernetes, Kafka: no requirement
justifies them. **Consequence.** The borders are enforced by a test, not by goodwill. Schemas and event tables make it
possible to move a module out later.

## ADR-002 Keep Python, FastAPI, SQLAlchemy, Alembic, PostgreSQL

**Why.** Architect, Hub and the news bots use the same tools, so knowledge and code patterns carry over.
**Rejected.** Supabase as the core: both free projects are taken, and rules would live in database policies that are hard
to test together with all modules. TypeScript on Workers: 10 ms of processor time per request on the free plan is too
little for Argon2.

## ADR-003 Wanger ID is its own OpenID Connect provider

**Decision.** Authorization code with PKCE, ES256 tokens for ten minutes, rotating refresh tokens. Google is an
upstream login. **Why.** Products verify tokens without a call, so they keep working when the Platform is down. No bill
per user. Telegram-only users need an account without an e-mail address, which rented identity services handle poorly.
**Rejected.** Auth0, Clerk, Supabase Auth: cost per user later, and Telegram linking would still be ours. Keycloak: more
memory than free hosting has. **Price.** We own security-critical code: see [5](05-security-assessment.md); an outside
review is recommended before paid users arrive.

## ADR-004 PostgreSQL is the queue

**Decision.** Jobs live in `core.jobs`, are written in the same transaction as the change that causes them, and are
taken with `SKIP LOCKED` and leases. No Redis. **Why.** Nothing is lost between "saved" and "queued", and there is no
second service to pay for. **Limit.** Hundreds of jobs a second, far above the need.

## ADR-005 Rate limits in memory

**Why.** One process. **Consequence.** Before a second instance runs, limits must move to a shared store. Login
throttling is already in the database.

## ADR-006 Credits are lots plus an append-only ledger

Every grant is a lot with an expiry date; spending takes the earliest expiry first; the ledger cannot be changed, by
trigger. A product may spend and refund only for its own members and only its own spending. Free monthly credits are
granted at the first use in a month, so idle accounts cost nothing.

## ADR-007 No payments, only their interface

`PaymentProvider` describes checkout and events. A sandbox implements it in development and refuses to exist when
deployed. Which provider can serve the owner's country is a legal question that is still open (D6).

## ADR-008 Analytics accepts only declared events

Names and property types are declared first; free text is impossible, so messages and names cannot enter by accident.
People appear only with consent, as a pseudonym per product. Sensitive products never send people at all.

## ADR-009 Products keep their data

The Platform stores accounts, plans, counts and messages it sends. Medication, cycle, course and design data stay in the
products. MedTrack keeps its own sign-in until its owner decides otherwise, because of its ADR-0002.

## ADR-010 Hosting: Render, Neon, Cloudflare Pages

All free. See [8](08-cost-analysis.md). A container and plain PostgreSQL keep every other host possible.

## ADR-011 One repository

Backend, dashboard, SDKs and contract change together and are tested together. SDKs can be published from here later;
until the API is stable they stay unpublished. The repository may be public because nothing secret is in it; whether it
should be is the owner's decision (D5).

## Technology evaluation

| Technology | Suitability | Free plan | Limits | Security | Scales to | Complexity | Verdict |
|---|---|---|---|---|---|---|---|
| FastAPI, Python 3.13 | High; known in the team | open source | one core per process | typed input | several processes | low | **use** |
| PostgreSQL 16 | High; ledger, queue, search in one | through Neon | one writer | roles, TLS | far beyond need | low | **use** |
| Neon | High; sleeps when idle | 100 CU-hours, about 1 GB | writes stop at the limit | TLS, branches | paid by use | low | **use** |
| Render | Good; runs containers | 750 hours | sleeps; no worker | managed TLS | paid instances | low | **use**, move first when growing |
| Cloudflare Pages | High for static files | generous | no server code | headers, DDoS protection | very far | low | **use** |
| Redis | Not needed yet | one small store at Render, not durable | memory | one more secret | — | medium | later, with a second instance |
| Supabase | Good product, no free project left | taken | pauses after a week idle | RLS | paid | medium | not for the Platform |
| Railway | Good | small credit; sources disagree on the amount | credit ends | — | paid by use | low | alternative to Render |
| AWS | Strong | credits, then paid | bills by surprise | strongest set | unlimited | high | not now |
| Cloudflare Workers | Bad fit | 10 ms CPU | no Python stack of this size | strong | very far | medium | not for the API |
| React, Vite, TypeScript | High; used by three products | open source | — | no inline code, strict CSP | — | low | **use** |
| Kubernetes, Kafka | No requirement | — | — | — | — | very high | **rejected** |
