#!/usr/bin/env bash
# Run only against an isolated project with disposable volumes.
set -euo pipefail
case "${1:-}" in
  "") flow="stack_flow.py" ;;
  --dispatch) flow="dispatch_flow.py" ;;
  *) echo "Usage: $0 [--dispatch]" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/../.."
compose=(docker compose --env-file .env.example -p "stack-test-$$-$RANDOM")
export PUBLIC_PORT=0
export API_SERVICE_TOKEN="$(openssl rand -hex 32)"
fixture=""
cleanup() {
  "${compose[@]}" --profile test down -v --rmi local
  if [[ -n "$fixture" ]]; then
    rm -f "$fixture/cert.pem" "$fixture/key.pem"
    rmdir "$fixture"
  fi
}
trap cleanup EXIT
if [[ "$flow" == dispatch_flow.py ]]; then
  fixture=$(mktemp -d)
  export TELEGRAM_FIXTURE_DIR="$fixture"
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=api.telegram.org' \
    -addext 'subjectAltName=DNS:api.telegram.org' -keyout "$fixture/key.pem" -out "$fixture/cert.pem"
  compose+=(-f docker-compose.yml -f deploy/tests/telegram.compose.yml)
fi
"${compose[@]}" up -d --build --wait proxy
COMPANY_ID=$("${compose[@]}" exec -T sla python - <<'PY'
import httpx
with httpx.Client(base_url="http://proxy:8080") as client:
    client.get("/login").raise_for_status()
    assert client.get("/internal/bot/v1/config").status_code == 404
    admin = client.post("/api/auth/register", json={
        "login": "test-admin", "password": "test-password", "fullName": "Admin", "role": "admin"
    }).raise_for_status().json()
    company = client.post("/api/company", json={"name": "Test company"},
                          headers={"Authorization": "Bearer " + admin["accessToken"]})
    print(company.raise_for_status().json()["company"]["id"])
PY
)
export COMPANY_ID
"${compose[@]}" run --rm --no-deps bot-setup
"${compose[@]}" run --rm --no-deps -T -e API_SERVICE_TOKEN -e COMPANY_ID -e BOT_TOKEN=stub bot python - < "deploy/tests/$flow"
