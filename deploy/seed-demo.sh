#!/usr/bin/env bash
# Only for the local Compose demo. Never reuse these accounts in production.
set -euo pipefail
cd "$(dirname "$0")/.."
project=${1:-tuss-check}
dc() { docker compose --env-file .env.example -p "$project" "$@"; }
db() {
  dc exec -T postgres sh -c 'psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
}
existing=$(db <<<"SELECT count(*) FROM users WHERE login IN ('stand.admin','stand.l1','stand.l2','stand.chat');")
if [[ "$existing" != 0 ]]; then
  echo "Найдены логины stand.* ($existing из 4). Данные оставлены без изменений."
  exit 0
fi
COMPANY_ID=$(dc exec -T bot python - accounts < deploy/seed_demo.py)
API_SERVICE_TOKEN=$(openssl rand -hex 32)
export COMPANY_ID API_SERVICE_TOKEN
revoke() {
  dc exec -T -e API_SERVICE_TOKEN postgres sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
\getenv token API_SERVICE_TOKEN
UPDATE bot_service_tokens SET revoked_at=now()
WHERE token_hash=encode(public.digest(:'token','sha256'),'hex');
SQL
}
trap revoke EXIT
dc run --rm --no-deps -T bot-setup
dc exec -T -e API_SERVICE_TOKEN -e COMPANY_ID -e BOT_TOKEN=stub -e API_MODE=http bot python - tickets < deploy/seed_demo.py
