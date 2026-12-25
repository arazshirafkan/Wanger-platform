#!/usr/bin/env bash
# Encrypted backup: DATABASE_URL (direct, not pooled) and BACKUP_PASSPHRASE in, one file out.
# usage: backup.sh wanger.dump.enc       Next to it, wanger.dump.enc.counts holds the number of rows of every table.
set -euo pipefail
: "${DATABASE_URL:?}" "${BACKUP_PASSPHRASE:?}"
umask 077
out="${1:?name of the backup file}"
here=$(cd "$(dirname "$0")" && pwd)
trap 'rm -f "$out.part" "$out.counts.part"' EXIT
# One transaction stays open, so that the counts and the dump see exactly the same moment.
coproc KEEP { psql "$DATABASE_URL" -XqAt -v ON_ERROR_STOP=1; }
keep=$KEEP_PID
echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();" >&"${KEEP[1]}"
read -r -t 60 snapshot <&"${KEEP[0]}" || { echo "cannot open the database" >&2; exit 1; }
{ cat "$here/counts.sql"; echo "\\echo end"; } >&"${KEEP[1]}"
while read -r -t 600 line <&"${KEEP[0]}" && [ "$line" != end ]; do echo "$line"; done >"$out.counts.part"
[ "${line:-}" = end ] || { echo "cannot count the rows" >&2; exit 1; }
pg_dump --snapshot="$snapshot" --format=custom --no-owner --no-privileges "$DATABASE_URL" |
  openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass env:BACKUP_PASSPHRASE -out "$out.part"
echo "COMMIT; \\q" >&"${KEEP[1]}"
wait "$keep"
mv "$out.part" "$out"
mv "$out.counts.part" "$out.counts"
sha256sum "$out"
