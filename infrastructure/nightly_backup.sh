#!/usr/bin/env bash
# Backup that proves itself: dump, encrypt, restore into a throw-away server, compare.  usage: nightly_backup.sh out.enc
# For a GitHub runner (Ubuntu with Docker and sudo). DATABASE_URL and BACKUP_PASSPHRASE as in backup.sh.
set -euo pipefail
out="${1:?name of the backup file}"
here=$(cd "$(dirname "$0")" && pwd)
major=$(($(psql "$DATABASE_URL" -XAtc "SHOW server_version_num") / 10000))
# pg_dump must not be older than the server.
if [ ! -x "/usr/lib/postgresql/$major/bin/pg_dump" ]; then
  sudo apt-get update -qq && sudo apt-get install -yqq postgresql-common >/dev/null
  sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y >/dev/null
  sudo apt-get install -yqq "postgresql-client-$major" >/dev/null
fi
export PATH="/usr/lib/postgresql/$major/bin:$PATH"
"$here/backup.sh" "$out"
name="restore-$$"
docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=restore -p 127.0.0.1::5432 "postgres:$major-alpine" >/dev/null
trap 'docker stop "$name" >/dev/null' EXIT
port=$(docker port "$name" 5432/tcp | head -1 | sed 's/.*://')
scratch="postgresql://postgres:restore@127.0.0.1:$port/postgres"
# The image starts a first server for its set-up without TCP, so an answer over TCP means that it is ready.
for _ in $(seq 60); do psql "$scratch" -XAtc "SELECT 1" >/dev/null 2>&1 && break; sleep 1; done
DATABASE_URL="$scratch" "$here/restore.sh" "$out"
