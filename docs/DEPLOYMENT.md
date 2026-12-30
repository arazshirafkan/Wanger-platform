# Deployment on free plans

Nothing here has been carried out: it needs the owner's accounts. Order matters. No step needs a payment method unless
the provider asks for one; if one does, stop and decide.

| Part | Where | Free limit that matters |
|---|---|---|
| Database | Neon Free | 100 compute hours a month; writes fail above the storage limit |
| API and worker | Render Free web service | sleeps when idle, so the first visit is slow |
| Dashboard | Cloudflare Pages | static files only |
| Mail | Resend or Brevo Free | 100 or 300 mails a day |

1. **Neon**: create a project (PostgreSQL 16 or newer, Frankfurt). Copy the *pooled* connection string.
2. **Secrets**: `cd backend && uv run wanger-platform generate-secrets`. Keep the output in a password manager.
   Losing `WP_SECRET_KEY` makes webhook secrets unreadable and unlinks statistics from accounts.
3. **Google**: in Google Cloud create an OAuth *web application* client. Redirect address:
   `https://<api>/login/google/callback`. Optional: without it, people sign in with address and password.
4. **Mail**: create the key and verify the sender. Resend needs a domain you own; Brevo accepts a single verified
   address (check this in your account). Without mail, only Google sign-in works.
   Bounces: point the provider's webhook at `https://<api>/v1/mail/resend/events` (events *bounced* and *complained*) and
   put its signing secret into `WP_EMAIL_WEBHOOK_SECRET`. For Brevo use a long random word as the secret and
   `https://wanger:<secret>@<api>/v1/mail/brevo/events`.
5. **Render**: New → Blueprint → this repository. Fill in the values it asks for. `WP_OWNER_EMAILS` is your address,
   `WP_PUBLIC_URL` the address Render gives you. Choose that address with care: products pin it as the token issuer.
6. **Cloudflare Pages**: connect the repository. Build command
   `cd sdks/typescript && npm ci && cd ../../dashboard && npm ci && npm run build`, output `dashboard/dist`, variable
   `VITE_PLATFORM_URL=https://<api>`. Put the address of the site into `WP_DASHBOARD_URL` and `WP_CORS_ORIGINS`
   *before* the API starts for the first time, because the first start registers the dashboard's sign-in client.
7. **Waking up**: in the GitHub repository set the variable `PLATFORM_URL` and the secret `WP_TICK_SECRET`. The workflow
   `tick.yml` then runs due work every half hour. GitHub may run scheduled workflows late. A failed run means that the
   platform does not answer or that an alert reached nobody: leave GitHub's mail about failed workflows switched on.
8. **Your account**: sign in, open *My account → Two-step verification*, switch it on and keep the recovery codes.
   Administration opens only after a sign-in with that code. Link Telegram there too, to get alerts in both places.
9. **Backup**: create a second, **private** repository with one file in it. In this repository set the variable
   `BACKUP_REPO=<owner>/<name>` and the secrets `BACKUP_TOKEN` (fine-grained, only that repository, *Contents: write*),
   `BACKUP_DATABASE_URL` (the *direct* address, not the pooled one) and `BACKUP_PASSPHRASE` (long, also in your password
   manager). Start the workflow *Backup* once by hand. Every night it makes an encrypted copy, restores it, compares the
   row counts, and keeps the last 14.

## Check

- `/readyz` answers `ok`; `/.well-known/openid-configuration` shows your public address as `issuer`.
- Sign in at the dashboard with the second step: the administration pages open.
- Alerts: create a component on *Service status* with an address that does not exist. After a few checks a mail arrives.
  Delete the component again.
- *My account → Security events* shows your own network. If it shows another one, `WP_CLIENT_IP_HEADER` is wrong for
  this host and everybody shares one rate limit: fix it before inviting users.
- Register with another address: the mail arrives, not in spam.
- Restore the first backup into an empty Neon branch.

## Operations

- **When something breaks**: [INCIDENTS](INCIDENTS.md).
- **Backup by hand**, before a migration that removes something: `DATABASE_URL=<direct> BACKUP_PASSPHRASE=…
  infrastructure/backup.sh wanger-$(date +%F).enc`. `pg_dump` must be as new as the server. Do not keep backups in
  Actions artifacts of a public repository, even encrypted.
- **Restore**: `infrastructure/restore.sh` into an empty database, then switch `WP_DATABASE_URL`.
- **Rollback**: redeploy the previous commit in Render. A release accepts a database that a newer release has migrated,
  as long as the newer one declares it compatible (`core.schema_state.oldest_compatible`); otherwise it refuses to start
  and says so. CI starts the previous `main` on the new database for each pull request. Commits before migration `0002`
  do not have this and cannot start on a newer database.
- **Rotate `WP_SECRET_KEY`**: put the old value into `WP_PREVIOUS_SECRET_KEYS`, set the new one.
- **Rotate the signing key**: put the old *public* key into `WP_JWT_PREVIOUS_PUBLIC_KEYS` for a day, set the new one.
- **A key leaked**: revoke it on the product's page; it stops at once. For a user, end their sessions; tokens that were
  verified offline live 10 more minutes at most.
- **Unusual use**: a mail comes when a product uses five times its usual day; the floors are `WP_ALERT_USAGE_*`.
- **Queue**: failed jobs are on the page *Alerts and jobs*, with the reason and *Run again*.

## Repository settings for the owner

Protect `main`: pull request with one review, the CI jobs `backend`, `sdks`, `dashboard`, `recovery`, `image`, `secrets` and CodeQL
required, no force push. Turn on private vulnerability reporting, Dependabot alerts
and security updates. Secret scanning and push protection were already on when last checked.
