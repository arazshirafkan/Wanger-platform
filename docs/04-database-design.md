# 4. Database design

PostgreSQL 16, nine schemas, 57 tables, one migration (`0001`). Rules:

- Ids are UUIDv7: they sort by time and do not reveal counts. Times are `timestamptz` in UTC.
- **No foreign key crosses a schema.** Modules share plain `user_id` and `product_slug`. Deleting a person runs every
  module's hook in **one transaction**: everything or nothing (tested).
- Money is an integer in minor units, provider cost in millionths of a dollar, credits are integers.
- Codes, keys and tokens are stored as hashes. Webhook secrets and queued mail are encrypted.
- Lists page by id, never by offset.

```mermaid
erDiagram
  users ||--o{ identities : "google, telegram"
  users ||--o{ sessions : has
  users ||--o{ product_memberships : "uses product"
  users ||--o{ role_assignments : has
  sessions ||--o{ refresh_tokens : issues
  oauth_clients ||--o{ refresh_tokens : for
  products ||--o{ api_keys : has
  products ||--o{ webhook_endpoints : has
  webhook_endpoints ||--o{ webhook_deliveries : receives
  plans ||--o{ plan_features : allows
  plans ||--o{ subscriptions : "granted as"
  credit_accounts ||--o{ credit_lots : holds
  credit_accounts ||--o{ credit_transactions : explains
  notifications ||--o{ deliveries : "sent by channel"
  tickets ||--o{ messages : has
  tickets ||--o{ attachments : has
  components ||--o{ daily_uptime : measures
  incidents ||--o{ incident_updates : tells
  applications }o--|| developer_accounts : "owned by"
```

| Schema | Tables | Kept for |
|---|---|---|
| core | audit_log, jobs (and alembic_version) | audit: no automatic end; jobs: 7 days, failed 30 |
| identity | users, identities, sessions, refresh_tokens, authorization_codes, one_time_tokens, oauth_clients, client_grants, product_memberships, role_assignments, user_consents, security_events, login_throttles | security events 1 year; unverified accounts 7 days |
| connect | products, api_keys, webhook_endpoints, events, webhook_deliveries, api_usage | events 30 days; usage 400 days |
| billing | plans, plan_features, subscriptions, entitlement_overrides, usage_counters, usage_records, credit_accounts, credit_lots, credit_transactions, promotions, promotion_redemptions, provider_costs, invoices, payment_events | usage records 90 days; ledger: no automatic end |
| notifications | event_types, templates, notifications, deliveries, preferences, push_subscriptions | 90 days |
| support | categories, tickets, messages, attachments | closed tickets 2 years |
| status | components, daily_uptime, incidents, incident_updates, maintenance_windows | uptime 400 days |
| analytics | event_definitions, events, daily_metrics, retention_policies | raw 90 days by default, per product; daily counts stay |
| developer | accounts, applications, sdk_releases | while the account exists |

## What the database itself guarantees

- `core.refuse_change()` triggers refuse `UPDATE`, `DELETE` and `TRUNCATE` on the audit log and the credit ledger.
- Unique keys make repeats harmless: usage and credits per product and key, webhooks per endpoint and event, promotions
  per person, payment events per provider.
- Checks keep states inside their lists and balances at zero or above.
- After an account is deleted, ledger rows stay under an id that belongs to nobody. `RECOMMENDATION`: have a lawyer
  confirm the retention periods; they are engineering defaults.

## Changing it

Expand first, contract one release later; see [CONTRIBUTING](../CONTRIBUTING.md). Migrations run at start under an
advisory lock. Upgrade, full downgrade, upgrade again and "models equal migrations" are tested.

## Growth

Attachments live in the database (small, scanned by type) because object storage would be one more account. At about
half of the storage limit, move them to Cloudflare R2: only `support` changes. `analytics.events` is the first table to
partition by month.
