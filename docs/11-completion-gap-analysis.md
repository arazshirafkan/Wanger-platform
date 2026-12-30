# 11. Completion gap analysis

Audited: commit `8af2195`, 2026-12-25. Only this document was added; code, database schema, deployment and settings were
not changed. The auditor also wrote the code, so this is **not** an independent audit.

**Answer in short.** The eight modules work on a developer's machine. The platform is **not ready for production**:
it has never been deployed, its CI has never run, going back to an older version fails after the next migration, and
nobody is told when something breaks. Admin and audit exist in part; feature flags, central configuration and automation
do not exist.

## Since the audit

The text below describes commit `8af2195` and is not changed. Steps 1 to 8 of section 9 were built afterwards, except the items
under *Still open*:

| Finding | Now | Evidence |
|---|---|---|
| G1 rollback | Fixed, from migration `0002` on | `test_rollback_over_two_later_migrations` (two real additive migrations, back, new data, forward), `test_an_older_release_starts_on_a_newer_database`, `infrastructure/rollback_check.sh` in CI |
| G2 alerts | Fixed: mail, Telegram, and a failing workflow when nobody was reached | `test_outages_tell_the_right_people_once`, `test_alerts_nobody_heard_reach_the_outside_scheduler` |
| G2 failed notifications, unusual use, webhooks switched off | Fixed | `test_failing_notifications_raise_one_alert`, `test_unusual_use_is_reported_once_a_day`, `test_a_dead_receiver_is_switched_off_and_the_staff_told` |
| G3 failed jobs | Fixed: page with *Run again* | `test_a_failed_job_is_reported_seen_and_run_again`, E2E |
| G4 double runs | Fixed | `test_waiting_behind_slow_jobs_does_not_run_a_job_twice` |
| G5 leftovers | Fixed | `test_an_owner_can_reset_a_lost_factor` |
| G6 audit | Fixed, with search | `test_changes_by_staff_and_services_are_recorded` |
| G7, G8, G9 | Fixed | `test_maintenance_of_other_products_stays_hidden`, `test_only_owners_suspend_administrators` |
| Flags, settings | Built | `test_config.py`, SDK tests, E2E |
| Second factor, new-device mail, bounces | Built; bounces only with made-up reports | `test_second_factor.py`, `test_mail_provider_reports` |
| Automatic backup | Built and tried locally; the upload needs the owner's private repository | `infrastructure/nightly_backup.sh` in CI |
| Webhook contents in the contract | Built; every event a test publishes is held against it | `m/connect/events.py`, `test_the_contract_names_every_event_the_platform_publishes` |
| TypeScript SDK, breaking changes, image scan, SBOM, incident guide | Built | `sdks/typescript/test/live.ts`, `contracts/compatible.py`, CI, [INCIDENTS](INCIDENTS.md) |

**Still open**: everything marked *Owner* in section 8, a staging copy, deprecation headers, screens for retention policy, CSV export, support categories and the SDK list, action versions fixed to hashes
(only actions by GitHub itself are used), an outside security review, and automation rules (postponed on purpose).

## How to read this

- **VERIFIED means verified locally**, against a real PostgreSQL 16, on the commit above. Nothing is verified in production.
- Source paths start at `backend/src/wanger_platform/`, `modules/` is written `m/`. Test names are in `backend/tests/`
  unless a path is given. "E2E" is `dashboard/e2e/dashboard.e2e.mjs` in Chromium.
- *Probe* is a throw-away test written for this audit and not kept in the repository.

Runs for this audit:

| Run | Result |
|---|---|
| Backend tests | 163 passed, 92 % of lines |
| Python SDK, TypeScript SDK, dashboard | 9, 7 and 10 passed |
| E2E | passed |
| ruff, mypy strict | clean |
| pip-audit, npm audit (2) | no known vulnerability |
| Backup, restore, comparison | equal counts, about 1 s with test data; a cut-off file was refused |
| Container | built and run earlier the same day on the same code; not repeated |
| GitHub Actions | **0 runs ever** |

---

## 1. Implementation inventory

### 1. Wanger ID

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Registration, e-mail confirmation, password login | IMPLEMENTED AND VERIFIED | `m/identity/service.py`, `m/identity/pages.py` | `test_register_verify_login`, `test_registration_does_not_reveal_accounts`, E2E |
| Password reset ends all sessions | IMPLEMENTED AND VERIFIED | `m/identity/service.py` | `test_password_reset_ends_all_sessions` |
| Login throttling in the database | IMPLEMENTED AND VERIFIED | `m/identity/throttle.py` | `test_login_is_throttled` |
| OpenID Connect with PKCE, rotation, reuse detection | IMPLEMENTED AND VERIFIED | `m/identity/oauth.py`, `core/tokens.py` | `test_code_needs_verifier_and_works_once`, `test_refresh_rotation_and_reuse_detection`, `test_concurrent_code_exchange_has_one_winner` |
| Google sign-in | IMPLEMENTED BUT NOT VERIFIED | `m/identity/google.py` | Tested only against a stand-in: `test_google_sign_in_creates_then_finds_the_account`, `test_google_answers_are_checked` |
| Telegram accounts and linking | IMPLEMENTED AND VERIFIED | `m/identity/router.py` | `test_telegram_sync_is_stable_under_concurrency`, `test_linking_telegram_merges_the_profile` |
| Sessions, consents, export, deletion | IMPLEMENTED AND VERIFIED | `m/identity/router.py`, `core/lifecycle.py` | `test_account_page_actions`, `test_export_and_deletion_cover_every_module`, `test_deletion_is_all_or_nothing` |
| Mail when a new device signs in | NOT IMPLEMENTED | – | Only a password change sends a mail |
| Second factor, passkeys | NOT IMPLEMENTED | – | Staff depend on Google's second factor, which the code cannot check |

### 2. Wanger Billing

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Plans, limits, overrides | IMPLEMENTED AND VERIFIED | `m/billing/plans.py` | `test_entitlements_resolve_override_product_then_default`, `test_costs_and_plan_editing`, E2E |
| Usage limits | IMPLEMENTED AND VERIFIED | `m/billing/plans.py` | `test_quota_is_exact_under_concurrency` |
| Credit ledger, expiry, refunds | IMPLEMENTED AND VERIFIED | `m/billing/credits.py` | `test_concurrent_consumption_never_overspends`, `test_refunds_are_bounded_and_belong_to_the_product`, `test_the_ledger_cannot_be_rewritten` |
| Subscriptions, promotions | IMPLEMENTED AND VERIFIED | `m/billing/plans.py`, `m/billing/service.py` | `test_subscription_lifecycle`, `test_promotion_limits`, E2E |
| Provider cost reports | IMPLEMENTED AND VERIFIED | `m/billing/router.py` | `test_costs_and_plan_editing`, `test_every_sdk_method_reaches_the_api` |
| Warning when cost or credit use jumps | NOT IMPLEMENTED | – | – |
| Real amounts for credits and limits | BLOCKED | `seed.py` (all zero) | Owner's decision |
| Taking payments | NOT REQUIRED YET | `m/billing/payments.py` (interface and sandbox) | `test_payment_events`, `test_there_is_no_payment_provider_when_deployed` |

### 3. Wanger Connect

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Products, API keys, scopes, rotation | IMPLEMENTED AND VERIFIED | `m/connect/service.py` | `test_key_lifecycle`, `test_product_isolation` |
| Client credentials | IMPLEMENTED AND VERIFIED | `m/identity/oauth.py` | `test_client_credentials` |
| Signed webhooks with retries | IMPLEMENTED AND VERIFIED | `m/connect/service.py`, `core/outbound.py` | `test_signed_delivery`, `test_failed_delivery_is_retried_then_given_up`, `test_webhooks_cannot_reach_internal_addresses` |
| API usage counts | IMPLEMENTED AND VERIFIED | `m/connect/service.py` | `test_usage_is_counted` |
| Editing and deleting webhooks, new webhook secret | IMPLEMENTED BUT NOT VERIFIED | `m/connect/router.py` | No test was found that calls these paths with valid data |

### 4. Wanger Notification

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Inbox, templates, preferences, scheduling | IMPLEMENTED AND VERIFIED | `m/notifications/service.py` | `test_send_once_in_the_persons_language`, `test_preferences_count_at_sending_time`, `test_cancel_scheduled` |
| Neutral text for sensitive products, marketing consent | IMPLEMENTED AND VERIFIED | `m/notifications/service.py` | `test_sensitive_products_reveal_nothing_outside`, `test_marketing_needs_consent` |
| E-mail, Telegram | IMPLEMENTED BUT NOT VERIFIED | `m/notifications/channels.py` | Requests checked with stand-ins: `test_mail_providers`, `test_telegram_errors_do_not_contain_the_token`; never sent for real |
| Web push | IMPLEMENTED BUT NOT VERIFIED | `m/notifications/webpush.py` | `test_web_push_encryption_matches_rfc_8291`; no real push service |
| Bounce and complaint handling | NOT IMPLEMENTED | – | Mail keeps going to dead addresses |
| Quiet hours, mobile push | NOT REQUIRED YET | – | – |

### 5. Wanger Support

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Tickets, internal notes, queue, search | IMPLEMENTED AND VERIFIED | `m/support/service.py`, `m/support/router.py` | `test_conversation_and_internal_notes`, `test_who_can_see_a_ticket`, `test_queue_search_and_triage`, E2E |
| Attachments | IMPLEMENTED AND VERIFIED | `m/support/service.py` | `test_attachments`, `test_disguised_files_are_refused`; no virus scan |
| Staff are told about a new ticket | NOT IMPLEMENTED | – | Staff must open the desk to see it |
| Response-time targets | NOT REQUIRED YET | – | – |
| AI help | NOT REQUIRED YET | `m/support/assistant.py` (interface) | – |

### 6. Wanger Status

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Probes, heartbeats, automatic incidents | IMPLEMENTED AND VERIFIED | `m/status/service.py` | `test_an_outage_opens_and_closes_an_incident`, `test_heartbeats` |
| Manual incidents, maintenance, public page | IMPLEMENTED AND VERIFIED | `m/status/router.py` | `test_manual_incidents_and_hidden_components`, `test_maintenance_hides_failures` |
| Watching the platform itself from outside | NOT IMPLEMENTED | – | If the platform is down, its status page is down too |

### 7. Wanger Analytics

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Declared events, consent, pseudonyms | IMPLEMENTED AND VERIFIED | `m/analytics/service.py` | `test_only_defined_events_are_stored`, `test_users_need_consent_and_withdrawing_it_erases`, `test_sensitive_products_never_have_actors` |
| Daily counts, returning users, CSV, retention | IMPLEMENTED AND VERIFIED | `m/analytics/service.py`, `m/analytics/router.py` | `test_metrics_and_export`, `test_retention_hides_small_groups`, `test_raw_events_are_deleted_after_the_policy` |

### 8. Wanger Developer Platform

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Applications, sandbox, review, suspension | IMPLEMENTED AND VERIFIED | `m/developer/service.py`, `m/developer/router.py` | `test_sandbox_review_live_suspend`, `test_outside_applications_cannot_get_internal_rights` |
| Python SDK | IMPLEMENTED AND VERIFIED | `sdks/python/src/wanger_sdk/` | `test_every_sdk_method_reaches_the_api`, `test_the_sdk_verifies_real_tokens` |
| TypeScript SDK | IMPLEMENTED BUT NOT VERIFIED | `sdks/typescript/src/` | 7 tests with a fake server; types come from the contract; never run against the real API |
| Published packages | NOT REQUIRED YET | – | First needed with the first outside product |

### 9. Wanger Admin

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Users, products, plans, tickets, incidents, applications | IMPLEMENTED AND VERIFIED | `dashboard/src/admin/people.tsx`, `dashboard/src/admin/platform.tsx` | E2E |
| Coverage of all staff functions | PARTIALLY IMPLEMENTED | same | No screen for the analytics retention policy, CSV export, support categories and the SDK list |
| Audit page for administrators | PARTIALLY IMPLEMENTED | `dashboard/src/app.tsx` | **Defect G7**: the menu shows it to admins, the API allows only owners |
| Failed background jobs | NOT IMPLEMENTED | – | They can only be seen with SQL |

### 10. Wanger Audit

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Append-only log of staff actions | IMPLEMENTED AND VERIFIED | `core/principal.py`, `core/models.py` | `test_roles`, `test_the_ledger_cannot_be_rewritten`; an update was refused in the restored database too |
| Complete coverage | PARTIALLY IMPLEMENTED | `m/connect/router.py`, `m/notifications/router.py`, `m/support/router.py` | Not recorded: webhook edit, delete and new secret; message templates; support categories |
| Search, filter, export | NOT IMPLEMENTED | `m/identity/router.py` (plain list) | – |

### 11. Wanger Config

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Settings of the platform itself, unsafe values refused | IMPLEMENTED AND VERIFIED | `core/config.py` | `test_unsafe_production_settings_are_refused`, `test_a_wrong_configuration_does_not_print_secrets` |
| Central settings for products | NOT IMPLEMENTED | – | – |
| Feature flags and emergency switch | NOT IMPLEMENTED | – | Plan limits are not a substitute: they are per plan, not per release |

### 12. Wanger Automation

| Feature | Status | Source | Evidence |
|---|---|---|---|
| Scheduled internal jobs | IMPLEMENTED AND VERIFIED | `core/jobs.py` | `test_failing_jobs_back_off_and_die`, `test_the_worker_wakes_on_commit_and_stops` |
| Waking a sleeping host | IMPLEMENTED BUT NOT VERIFIED | `main.py`, `.github/workflows/tick.yml` | Endpoint: `test_tick_needs_its_secret`; workflow never ran |
| Rules such as "when X happens, do Y" | NOT IMPLEMENTED | – | Products can build this with webhooks |

### Cross-cutting requirements

| Requirement | Status | Source | Evidence or gap |
|---|---|---|---|
| RBAC and boundaries | PARTIALLY IMPLEMENTED | `core/principal.py`, `m/identity/service.py` | Strong: `test_every_operation_needs_credentials_unless_listed`, `test_admin_operations_refuse_ordinary_users`, `test_product_administrators_stay_in_their_product`, probe with five staff roles. Open: G8, G9 |
| Secrets and keys | IMPLEMENTED AND VERIFIED | `core/security.py`, `core/tokens.py` | `test_encryption_survives_key_rotation`, `test_generated_secrets_make_a_valid_production_configuration`. No rotation drill for the signing key |
| Audit logging | PARTIALLY IMPLEMENTED | see module 10 | G6 |
| Backup | PARTIALLY IMPLEMENTED | `infrastructure/backup.sh` | Works by hand; nothing runs it |
| Disaster recovery test | PARTIALLY IMPLEMENTED | `infrastructure/restore.sh` | Local only; no written recovery targets; not in CI |
| Logging and errors | IMPLEMENTED AND VERIFIED | `core/logging.py`, `core/errors.py` | `test_secrets_never_reach_the_logs`, `test_errors_headers_and_request_ids` |
| CI/CD | IMPLEMENTED BUT NOT VERIFIED | `.github/workflows/ci.yml`, `render.yaml` | 0 runs; no staging copy |
| API versioning | PARTIALLY IMPLEMENTED | `contracts/openapi.json` | `/v1` and `test_the_published_contract_is_current`; nothing detects a *breaking* change; no deprecation header |
| Privacy and deletion | PARTIALLY IMPLEMENTED | `core/lifecycle.py` | Every module deletes; leftovers: G5 |
| Background jobs | PARTIALLY IMPLEMENTED | `core/jobs.py` | `test_parallel_workers_share_the_queue`, `test_jobs_of_a_crashed_worker_run_again`; G3, G4 |
| Feature flags | NOT IMPLEMENTED | – | – |
| Central administration | PARTIALLY IMPLEMENTED | see module 9 | – |
| Documentation | PARTIALLY IMPLEMENTED | `docs/`, `/docs` | Rollback text in `docs/DEPLOYMENT.md` is wrong (G1); no incident guide |
| Monitoring and alerts | PARTIALLY IMPLEMENTED | `m/status/service.py` | Detects product outages; **tells nobody** (G2) |
| Rate limiting | IMPLEMENTED AND VERIFIED | `core/ratelimit.py` | `test_rate_limits_answer_with_retry_after`; one process only |
| Idempotency | IMPLEMENTED AND VERIFIED | `m/billing/credits.py`, `m/notifications/service.py` | `test_consume_is_idempotent`, `test_concurrent_repeats_of_one_request_count_once`; not for new tickets |
| Graceful degradation | PARTIALLY IMPLEMENTED | both SDKs, `core/jobs.py` | Retries, time limits, offline tokens. No remembered answer when the platform is away |
| Supply chain | PARTIALLY IMPLEMENTED | lock files, `.github/dependabot.yml` | Actions and base images fixed to versions, not hashes; image not scanned; no parts list (SBOM) |
| Migration | IMPLEMENTED AND VERIFIED | `migrations/versions/0001_initial_schema.py` | `test_the_models_match_the_migrations`; up, down, up in each test run |
| Rollback | PARTIALLY IMPLEMENTED | `Dockerfile`, `cli.py` | **G1** |
| Cross-product contracts | PARTIALLY IMPLEMENTED | `contracts/openapi.json` | No product uses them; webhook contents are not in the contract |

---

## 2. Missing functionality

Defects found by this audit:

| # | Defect | Proof | Severity |
|---|---|---|---|
| G1 | **Rollback fails.** Each start runs `migrate`. An older image does not know a newer schema version, so it stops: `Can't locate revision identified by '0002'` | Probe: version set to `0002`, exit code 1 | **High** |
| G2 | **No alert reaches a person**: product outage, dead job, failed mail, cost jump, new ticket | Code reading; probe: a dead job, 0 mails, `/readyz` still `ok` | **High** |
| G3 | Failed jobs are invisible and cannot be started again without SQL | No endpoint reads `core.jobs` | Medium |
| G4 | A batch of 20 jobs gets one lease but only 4 run at once. If the batch lasts longer than the lease (5 minutes), waiting jobs run twice | Probe with a shortened lease: 12 of 20 ran twice. With today's short jobs it is unlikely; credits are protected by their keys, mails are not | Medium |
| G5 | After deletion a name can remain in the free "reason" of the audit log for ever, and the address in finished mail jobs for 7 days | Probe | Medium |
| G6 | Some changes are not in the audit log | Section 1, module 10 | Medium |
| G7 | Administrators see an audit page that always refuses them | `dashboard/src/app.tsx` against `m/identity/router.py` | Low |
| G8 | Staff of one product can read planned maintenance of all products | `list_maintenance` in `m/status/router.py` | Low |
| G9 | An administrator can suspend another administrator; only owners are protected | Probe: 204 | Low |

Missing features, in order of use: alerts, job screen, feature flags with emergency switch, central product settings,
audit search, automatic backup, new-device mail, bounce handling, second factor, automation rules.

## 3. Security gaps

| Gap | Risk | Severity |
|---|---|---|
| No outside review of self-written identity code | Unknown flaws | High before paid users |
| Staff second factor depends on Google settings | Takeover of an owner account | High |
| CodeQL and the CI secret scan never ran | Findings unseen | High, solved by a first run |
| `main` is unprotected; private vulnerability reports and Dependabot security updates are off (read through the API) | Unreviewed change reaches production | High, owner |
| G5, G6, G8, G9 | Privacy, tracing, boundaries | Medium to low |
| Actions not fixed to hashes; image not scanned | Supply chain | Medium |
| No mail for a new device | A stolen account stays unnoticed | Medium |
| The visitor's address behind Render is unproven | Wrong rate limits | Medium, check after deployment |

Good and confirmed: GitHub secret scanning and push protection are on; product-limited staff were refused or got 404 on
other products' data in every case tried except G8.

## 4. Database and migrations

- 57 tables in nine schemas (58 with Alembic's own); one migration. Append-only triggers on the audit log and the credit
  ledger. No foreign key crosses a schema.
- **G1**, and the only existing downgrade removes everything. No step from one real version to the next was ever tested.
- Eight foreign keys have no index of their own. Only `connect.webhook_deliveries.event_id` matters soon: the nightly
  deletion of old events reads the whole table. The others: `identity.client_grants`, `identity.authorization_codes` (2),
  `identity.refresh_tokens`, `billing.promotions`, `billing.subscriptions`, `support.tickets`.
- The audit log has no retention period (lawyer).
- Never tried: Neon, its pooler, its size limit. The code avoids prepared statements for poolers, but no pooler was used.

## 5. API and integration

- 126 paths, 149 operations, one error shape, one version. **No product is integrated.**
- Missing: a check for breaking changes, deprecation headers, webhook contents in the contract, a TypeScript test against
  the real API, a guide with a complete example, remembered answers in the SDKs when the platform is away.
- Wanger Hub still has the same purpose (owner's decision D1).

## 6. Infrastructure and operations

| Item | State |
|---|---|
| Deployment, domain, mail, Google, Telegram | BLOCKED: owner's accounts |
| Staging copy | NOT IMPLEMENTED |
| Alerts, outside uptime check | NOT IMPLEMENTED |
| Automatic backup | NOT IMPLEMENTED; needs a private place for the files |
| Recovery targets | Not written. With weekly backups by hand, up to a week can be lost |
| Incident guide | NOT IMPLEMENTED |
| Second instance | NOT REQUIRED YET; needs shared rate limits first |

## 7. Test coverage

| Part | Lines covered |
|---|---|
| core | 97 % |
| analytics | 96 % |
| billing | 93 % |
| identity, notifications, status | 92 % |
| support | 91 % |
| developer | 88 % |
| connect | 87 % |
| command line (`cli.py`) | 37 % |

Weak or untested: product creation and sign-in client changes (`m/connect/router.py`; partly used by E2E), command line,
webhook edit and delete, rollback, restore in CI, Safari and Firefox, screen readers, long load, real outside services.

## 8. Remaining work by priority

| Priority | Work | Who |
|---|---|---|
| **P0** before deployment | G1 rollback; G2 alerts by Telegram or mail to owners; G3 job screen; first green CI run | C; the CI run needs a pull request |
| **P0** | Accounts, secrets, branch protection, plan amounts | **Owner** |
| **P1** before the first product | G4–G9; feature flags with emergency switch; product settings; backup workflow; restore test in CI; breaking-change check; webhook contents; TypeScript test against the API; incident guide | C |
| **P2** before public registration | New-device mail, bounces, audit search, hashes for actions, image scan and SBOM, missing admin screens, index | C |
| **P2** | Terms, privacy notice, retention | **Owner, lawyer** |
| **P3** before paid users | Second factor, outside review, automation rules, shared rate limits | C and owner |

C = can be done by Claude in this repository without any account.

## 9. Implementation sequence

1. **Rollback (G1)**: an older image must accept a newer schema and start. Test with a second, additive migration.
2. **Jobs (G3, G4)**: lease per running job; staff list and "run again".
3. **Alerts (G2)**: one internal alert function, sent once per problem, to owners by mail and Telegram.
4. **Boundaries, audit, privacy (G5–G9)**, audit search, new-device mail, index.
5. **Wanger Config**: flags (on/off, share of users, per product, emergency switch) and settings per product, with SDK
   support, a remembered last answer, admin screen and audit entries.
6. **Contracts**: breaking-change check, webhook contents, deprecation header, TypeScript test.
7. **Operations**: backup workflow, restore test in CI, hashes, image scan, SBOM, incident guide, corrected deployment
   text, missing admin screens.
8. **Full test run, then a pull request**, so that CI and CodeQL run for the first time.
9. *Owner*: accounts and settings. Then deployment, checks on the real host, restore on Neon.
10. First bot, two weeks.

Automation rules come after step 10: no product has asked for one yet, and webhooks cover the need.

## 10. Production readiness

| Area | Ready? | Reason |
|---|---|---|
| Functions of the eight modules | Yes, locally | Tests above |
| Admin and audit | Partly | G3, G6, G7 |
| Config, automation | No | Not built; only flags are needed before products |
| Security | Not for paid or sensitive use | No outside review; CI scans never ran |
| Operations | **No** | G1, G2, no automatic backup, never deployed |
| Integration | No | No product connected |

**Decision: not ready for production.** After steps 1–8 it is ready for a *trial deployment*. After steps 9–10 it can be
judged for real users.
