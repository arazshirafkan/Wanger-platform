# 9. Testing strategy

Principle: test what can hurt people, with as little pretending as possible. The database is always a real PostgreSQL.
Only the outside world is replaced: Google, mail, Telegram, push services.

| Level | What | Where | Result on 2026-12-25 |
|---|---|---|---|
| Rules of the architecture | module borders, no foreign keys between schemas, every module joins deletion | `test_core.py` | pass |
| Backend, through HTTP | all modules, 210 tests, 93 % of lines | `backend/tests` | pass |
| Concurrency | parallel spending, quotas, code exchange, workers | same | pass |
| Migrations | up, down, up; models equal schema | same | pass |
| Contract | published API equals the code | `test_core.py`, CI | pass |
| Python SDK | 11 tests, both clients; plus every method against the real application | `sdks/python/tests` | pass |
| TypeScript SDK | 8 tests; plus sign-in, every service method and a webhook against the real platform | `sdks/typescript/test` | pass |
| Dashboard | 10 tests | `dashboard/test` | pass |
| Whole journey in Chromium | register, plans, promotion, tickets, key, events, chart, flags, a failed job, two-step verification, phone, Persian, sign-out | `dashboard/e2e` | pass |
| Container | production settings, no rights, clean stop | by hand; build in CI | pass |
| Backup | restored into a new server, same rows in every table; a changed count is noticed | `nightly_backup.sh`, CI | pass |
| Rollback | two further migrations, back to this code, new data, forward again; an incompatible database is refused | `test_alerts.py`, `rollback_check.sh`, CI | pass |
| Compatibility | the API and the webhook contents only grow | `contracts/compatible.py`, CI | pass |
| Image | no known high weakness that has a fix | CI | pass |
| Load | see below | `backend/tests/load_smoke.py` | done, small |

## Load smoke

One process, local database, 10 parallel callers, 4 seconds per call type, on a four-core test machine. This says nothing
about the free host, which is slower.

| Call | Per second | Median | 95 % |
|---|---|---|---|
| Check a limit | 152 | 63 ms | 86 ms |
| Record usage | 117 | 84 ms | 104 ms |
| Spend credits (all from **one** account, the worst case) | 58 | 170 ms | 209 ms |

No errors, and afterwards balance, lots and ledger had the same sum.

## Not tested

- Anything on the real hosts: Render, Neon, Pages. The workflows *Tick* and *Backup* with real secrets.
- Real Google, mail, Telegram and browser push services.
- Safari, Firefox, screen readers. Hours of load. Penetration tests.
- Any product together with the Platform: none is integrated.

## When products join

Each integration needs four tests in the product: works; Platform answers with an error; Platform does not answer;
same request twice. Until a staging copy exists, use a `wk_test_` key: it cannot change credits, usage or messages.

## Quality gate

CI demands formatting, strict types, all tests, at least 88 % of lines, a current contract, no known high weakness, no
secrets in the history, and the browser journey.
