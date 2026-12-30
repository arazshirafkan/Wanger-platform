#!/usr/bin/env bash
# Can the previous release run on the database of this one?  usage: rollback_check.sh <checkout of the previous release>
# WP_DATABASE_URL must name an empty database.
set -euo pipefail
old="${1:?directory of the previous release}/backend"
new=$(cd "$(dirname "$0")/../backend" && pwd)
: "${WP_DATABASE_URL:?}"
if [ ! -d "$old/src/wanger_platform" ]; then echo "there is no previous release yet; nothing to check"; exit 0; fi
port=8020
(cd "$new" && uv run -q wanger-platform migrate && uv run -q wanger-platform seed)
cd "$old"
uv sync -q --locked
# The same commands as in the Dockerfile: this is what the host does after a rollback.
uv run -q wanger-platform migrate
uv run -q wanger-platform seed
uv run -q wanger-platform serve --port "$port" &
server=$!
trap 'kill "$server" 2>/dev/null; wait "$server" 2>/dev/null || true' EXIT
for _ in $(seq 40); do curl -fs "localhost:$port/readyz" >/dev/null && break; sleep 0.5; done
for page in /readyz /login /v1/plans /v1/products /v1/status /.well-known/jwks.json; do
  curl -fsS -o /dev/null "localhost:$port$page" || { echo "the previous release fails at $page" >&2; exit 1; }
done
echo "the previous release runs on the new database"
