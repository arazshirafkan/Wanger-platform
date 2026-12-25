# 10. Final recommendation

**Go on with the Platform as it is built: one application, one database, free hosting. Integrate one bot first. Do not
start a second centre.**

## Order

1. Repair the access model of Couples. It is independent of the Platform and more urgent.
2. Decide D1–D5, then deploy ([DEPLOYMENT](DEPLOYMENT.md)).
3. One bot for two weeks, then Architect.
4. Outside security review before the first paid user.

## Decisions for the owner

| # | Question | Recommendation |
|---|---|---|
| D1 | Wanger Hub or Platform? Both do the same | Platform. Freeze `mother_bot/hub`; keep the Telegram admin bot as a client of the Platform |
| D2 | One set of plan names, and the mapping of old plans | free, student, professional, studio, enterprise |
| D3 | How many credits and which limits per plan? **All are zero now** | Start low; measure the cost per credit first |
| D4 | Accounts: Render, Neon, Google client, mail, Telegram bot | See the deployment guide |
| D5 | Public or private repository, and which licence? | Public is acceptable: nothing secret is in it. Without a licence all rights are reserved. Decide before outsiders contribute |
| D6 | May a payment provider serve you, and which? | Ask a lawyer; build nothing before |
| D7 | Terms, privacy notice, retention periods | Lawyer; required before public registration |
| D8 | Does MedTrack's rule against sharing (its ADR-0002) stay? | Yes. Support link and status only |
| D9 | A domain of your own | Yes, before the first product depends on the address |
| D10 | Six copied news bots: one code base? | Yes, but after the pilot |
| D11 | Branch protection in all repositories | Yes, today; it is free for public repositories |

## Scores

0 to 10, given by the builder; read them with the reasons.

| Area | Score | Why not more |
|---|---|---|
| Architecture readiness | 8 | Borders are enforced; not proven by a real product |
| Security readiness | 7 | Good tests, own second factor; no outside review |
| Scalability | 6 | One process, limits in memory; the way to more is known |
| Maintainability | 8 | Strict types, tests, one repository; one maintainer |
| Cost efficiency | 9 | $0 now; free limits can stop writes |
| Integration readiness | 6 | SDKs and contract exist; no product integrated |
| Operational readiness | 6 | Alerts, nightly backup and rollback are built and tested; never deployed |

## Not built, on purpose

Payments, passkeys, automation rules (webhooks cover the need until a product asks), mobile push, AI answers in support (interface only), quiet hours for
notifications, a shared rate-limit store, object storage for attachments.
