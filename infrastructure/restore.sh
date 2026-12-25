#!/usr/bin/env bash
# Restores into an EMPTY database.  usage: DATABASE_URL=... BACKUP_PASSPHRASE=... restore.sh wanger.dump.enc
set -euo pipefail
: "${DATABASE_URL:?}" "${BACKUP_PASSPHRASE:?}"
in="${1:?name of the backup file}"
tables=$(psql "$DATABASE_URL" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')")
[ "$tables" = 0 ] || { echo "the target database is not empty; refusing" >&2; exit 1; }
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:BACKUP_PASSPHRASE -in "$in" |
  pg_restore --no-owner --no-privileges --exit-on-error --single-transaction --dbname "$DATABASE_URL"
psql "$DATABASE_URL" -Atc "SELECT 'schema version ' || version_num FROM core.alembic_version"
