# Contributing

- Branch from `main`, open a pull request, keep it to one topic. `main` is only changed through reviewed pull requests
  with green CI.
- Run `make check test` first. After an API change run `make contract`; CI fails when `contracts/openapi.json` or the
  generated TypeScript types are stale.
- Never commit secrets, real user data or production addresses. CI scans the whole history.

## Module rules (a test enforces the first two)

1. A module imports other modules only through `identity.api` and `connect.api`. Everything else goes through jobs.
2. A module never reads or writes another module's tables, and no foreign key crosses a schema.
3. A module that stores something about a person registers `erase`, `export` and `merge` with `core.lifecycle`.
4. Writes that a product may repeat take an `idempotency_key`.
5. Errors are `AppError(status, code, message)`. Codes are part of the contract, messages are not.

## Database migrations

`cd backend && uv run alembic revision --autogenerate -m "what changes"`, then read and correct the file.

- Expand, then contract: a release may add; it may only remove what the previous release no longer uses. The old version
  must keep working on the new schema, because that is how a rollback works.
  CI tries it (`infrastructure/rollback_check.sh`).
- When that is impossible, the migration sets `core.schema_state.oldest_compatible` to its own number, so that an older
  release refuses to start instead of damaging data. Say it in the changelog: that release cannot be rolled back.
- Long index builds use `CONCURRENTLY` in their own migration. Take a backup before a migration that deletes anything.
- Published migrations are never edited.

## Versions

Semantic versioning, tags `vX.Y.Z`, and an entry in [CHANGELOG.md](CHANGELOG.md). The API version is in the path
(`/v1`). Within a version we only add: optional fields, new endpoints, new codes. CI compares
(`contracts/compatible.py`). A breaking change means `/v2`, with
`/v1` kept for at least six months and marked `deprecated`.
