#!/usr/bin/env bash
# Dedicated ephemeral project with an empty volume, never the user's Compose stack.
set -euo pipefail
cd "$(dirname "$0")/.."
export TAIYI_AUTH_TOKENS="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export TAIYI_HOST_PORT=0 TAIYI_PROVIDER=offline
unset TAIYI_API_KEY TAIYI_MODEL TAIYI_BASE_URL
project="taiyi-smoke-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
compose() { docker compose -f deploy/docker-compose.yml -p "$project" "$@"; }
trap 'compose down --volumes' EXIT
compose up --build -d --wait --wait-timeout 120
test "$(compose exec -T taiyi id -u)" = 10001
url="http://$(compose port taiyi 8080)"
curl -fsS "$url/" | grep -q 'id="root"'
test "$(curl -s -o /dev/null -w '%{http_code}' "$url/v1/config")" = 401
curl -fsS -H "Authorization: Bearer $TAIYI_AUTH_TOKENS" \
  -H 'Content-Type: application/json' -d '{"prompt":"hello","session_id":"restore"}' \
  "$url/v1/tasks" >/dev/null
compose up --force-recreate -d --wait --wait-timeout 120
url="http://$(compose port taiyi 8080)"
curl -fsS -H "Authorization: Bearer $TAIYI_AUTH_TOKENS" "$url/v1/sessions/restore/messages" \
  | python3 -c 'import json,sys; assert any(m["role"] == "user" for m in json.load(sys.stdin)["messages"])'
echo 'PASS: non-root, health, UI, authentication and persistent data after container replacement'
