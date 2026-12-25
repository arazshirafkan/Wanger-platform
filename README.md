# Wanger Platform

The shared services of the Wanger products: one account, one credit balance, one support desk. One FastAPI application
on one PostgreSQL database, built from ten modules with strict borders.

| Module | What it does |
|---|---|
| **Wanger ID** (`identity`) | Accounts, OpenID Connect sign-in, sessions, Telegram linking, roles, consent, export, deletion |
| **Connect** (`connect`) | Product registry, API keys, signed webhooks, API usage |
| **Billing** (`billing`) | Plans, limits, AI credits (append-only ledger), promotions, payment interface (no payments) |
| **Notifications** (`notifications`) | In-app inbox, e-mail, Telegram, web push; preferences per product, topic and channel |
| **Support** (`support`) | Tickets, attachments, internal notes, staff desk |
| **Status** (`status`) | Checks, heartbeats, incidents, public status page |
| **Analytics** (`analytics`) | Declared events only, pseudonymous, daily counts, retention |
| **Developer platform** (`developer`) | Accounts, applications, sandbox, review, SDK registry |
| **Config** (`config`) | Feature flags with an emergency switch, settings per product |
| **Operations** (`operations`) | Alerts to the staff, failed jobs |

`backend/` the service · `dashboard/` user and staff web app (Persian and English) · `sdks/` Python and TypeScript ·
`contracts/` the published API · `infrastructure/` backup and restore · `docs/` audit, design and plans.

## Run it

Needs [uv](https://docs.astral.sh/uv/), Node 22 and Docker (or any PostgreSQL 16).

```sh
make setup
cp .env.example backend/.env
docker compose up -d postgres
make dev                       # http://localhost:8000/docs
cd dashboard && npm run dev    # http://localhost:5173
```

Without a mail provider, mails are printed in the terminal: that is where the confirmation link is. Put your address in
`WP_OWNER_EMAILS` before you register, and that account becomes the owner.

`make check` lints and type-checks, `make test` runs all tests, `make e2e` drives the product in a real browser, and
`make contract` renews the published API after a change.

## Read next

- [Report (Persian, all 19 sections)](docs/REPORT.fa.md) · [Deployment on free plans](docs/DEPLOYMENT.md) ·
  [When something breaks](docs/INCIDENTS.md)
- [1 Audit](docs/01-ecosystem-audit.md) · [2 Decisions](docs/02-architecture-decisions.md) ·
  [3 Architecture](docs/03-system-architecture.md) · [4 Database](docs/04-database-design.md) ·
  [5 Security](docs/05-security-assessment.md) · [6 Integration matrix](docs/06-integration-matrix.md) ·
  [7 Roadmap](docs/07-implementation-roadmap.md) · [8 Costs](docs/08-cost-analysis.md) ·
  [9 Testing](docs/09-testing-strategy.md) · [10 Recommendation](docs/10-final-recommendation.md) ·
  [11 Gap analysis](docs/11-completion-gap-analysis.md)
- [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [Changelog](CHANGELOG.md)

**State:** built and tested locally; not deployed, and no product uses it yet. There is no licence file: until the owner
chooses one, all rights are reserved.
