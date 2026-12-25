#!/usr/bin/env bash
# Encrypted backup: DATABASE_URL and BACKUP_PASSPHRASE in, one file out.  usage: backup.sh wanger.dump.enc
set -euo pipefail
: "${DATABASE_URL:?}" "${BACKUP_PASSPHRASE:?}"
umask 077
out="${1:?name of the backup file}"
trap 'rm -f "$out.part"' EXIT
pg_dump --format=custom --no-owner --no-privileges "$DATABASE_URL" |
  openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass env:BACKUP_PASSPHRASE -out "$out.part"
mv "$out.part" "$out"
sha256sum "$out"
