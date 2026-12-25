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
   `https://<api>/login/google/callback`. Staff can only work after a Google sign-in, so this step is required.
   Switch on 2-step verification for every staff account.
4. **Mail**: create the key and verify the sender. Resend needs a domain you own; Brevo accepts a single verified
   address (check this in your account). Without mail, only Google sign-in works.
5. **Render**: New → Blueprint → this repository. Fill in the values it asks for. `WP_OWNER_EMAILS` is your address,
   `WP_PUBLIC_URL` the address Render gives you. Choose that address with care: products pin it as the token issuer.
6. **Cloudflare Pages**: connect the repository. Build command
   `cd sdks/typescript && npm ci && cd ../../dashboard && npm ci && npm run build`, output `dashboard/dist`, variable
   `VITE_PLATFORM_URL=https://<api>`. Put the address of the site into `WP_DASHBOARD_URL` and `WP_CORS_ORIGINS`
   *before* the API starts for the first time, because the first start registers the dashboard's sign-in client.
7. **Waking up**: in the GitHub repository set the variable `PLATFORM_URL` and the secret `WP_TICK_SECRET`. The workflow
   `tick.yml` then runs due work every half hour. GitHub may run scheduled workflows late.

## Check

- `/readyz` answers `ok`; `/.well-known/openid-configuration` shows your public address as `issuer`.
- Sign in with Google at the dashboard: the administration menu appears.
- *My account → Security events* shows your own network. If it shows another one, `WP_CLIENT_IP_HEADER` is wrong for
  this host and everybody shares one rate limit: fix it before inviting users.
- Register with another address: the mail arrives, not in spam.
- Take a backup and restore it into an empty Neon branch.

## Operations

- **Backup**: `DATABASE_URL=<direct, not pooled> BACKUP_PASSPHRASE=… infrastructure/backup.sh wanger-$(date +%F).enc`,
  weekly and before each migration, stored outside Neon. `pg_dump` must be as new as the server. Do not keep backups in
  Actions artifacts of a public repository, even encrypted.
- **Restore**: `infrastructure/restore.sh` into an empty database, then switch `WP_DATABASE_URL`.
- **Rollback**: redeploy the previous commit in Render. Migrations only add, so the older version keeps working.
- **Rotate `WP_SECRET_KEY`**: put the old value into `WP_PREVIOUS_SECRET_KEYS`, set the new one.
- **Rotate the signing key**: put the old *public* key into `WP_JWT_PREVIOUS_PUBLIC_KEYS` for a day, set the new one.
- **A key leaked**: revoke it on the product's page; it stops at once. For a user, end their sessions; tokens that were
  verified offline live 10 more minutes at most.
- **Queue**: jobs with `status = 'dead'` in `core.jobs` need a person; `last_error` says why.

## Repository settings for the owner

Protect `main`: pull request with one review, the CI jobs `backend`, `sdks`, `dashboard`, `image`, `secrets` and CodeQL
required, no force push. Turn on private vulnerability reporting, Dependabot alerts, secret scanning and push protection.
