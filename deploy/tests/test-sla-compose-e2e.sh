#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "$0")/../.." && pwd)"
project="sla-e2e-$(date +%s)-$$-$RANDOM"
compose=(docker compose --env-file /dev/null --project-name "$project" --file "$repo_dir/docker-compose.yml")
export POSTGRES_USER=sla_e2e_admin
export POSTGRES_PASSWORD=sla-e2e-db-admin
export POSTGRES_DB=sla_e2e
export RABBITMQ_USER=sla_e2e_broker
export RABBITMQ_PASSWORD=sla-e2e-broker-admin
export REDIS_PASSWORD=sla-e2e-redis
export SECRET=sla-e2e-jwt
export SLA_DB_PASSWORD=sla-e2e-db
export SLA_AMQP_PASSWORD=sla-e2e-broker
export SLA_BACKGROUND_ENABLED=true
export PUBLIC_PORT=0
unset SLA_AMQP_URL

cleanup() {
    local status=$?
    if (( status != 0 )); then
        "${compose[@]}" ps --all
        "${compose[@]}" logs --no-color api proxy sla || true
    fi
    "${compose[@]}" down --volumes >/dev/null 2>&1 || true
    exit "$status"
}
trap cleanup EXIT

"${compose[@]}" up --detach --build --wait --wait-timeout 90 proxy sla
"${compose[@]}" exec -T sla python - <<'PYREGISTER'
import json
from urllib.request import Request, urlopen

payload = {
    "login": "sla-e2e-admin",
    "password": "sla-e2e-login-password",
    "fullName": "SLA E2E admin",
    "role": "admin",
}
request = Request(
    "http://proxy:8080/api/auth/register",
    data=json.dumps(payload).encode(),
    headers={"Content-Type": "application/json"},
)
with urlopen(request, timeout=5) as response:
    assert response.status == 201
PYREGISTER
"${compose[@]}" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
BEGIN;
INSERT INTO companies(id, name) VALUES ('00000000-0000-4000-8000-000000000001', 'SLA E2E');
UPDATE users SET company_id = '00000000-0000-4000-8000-000000000001'
WHERE login = 'sla-e2e-admin';
INSERT INTO company_sla_policies(company_id, version, is_active)
VALUES ('00000000-0000-4000-8000-000000000001', 1, true);
INSERT INTO company_schedules(company_id, day_of_week, is_working_day, start_time, end_time, timezone)
SELECT '00000000-0000-4000-8000-000000000001', day, true, '00:00', '23:59', 'UTC'
FROM generate_series(1, 7) AS day;
INSERT INTO bot_service_tokens(company_id, token_hash)
VALUES ('00000000-0000-4000-8000-000000000001', encode(digest('sla-e2e-bot-token-for-local-compose-tests', 'sha256'), 'hex'));
COMMIT;
SQL

"${compose[@]}" exec -T sla python -m compose_entrypoint python - <<'PY'
import json
import os
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text


def request(url, *, payload=None, token=None, expected=200, headers=None):
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
    data = json.dumps(payload).encode() if payload is not None else None
    try:
        with urlopen(Request(url, data=data, headers=headers), timeout=5) as response:
            assert response.status == expected, (url, response.status, expected)
            return json.load(response)
    except HTTPError as error:
        assert error.code == expected, (url, error.code, expected, error.read().decode())
        return json.load(error)


login = request(
    "http://proxy:8080/api/auth/login",
    payload={"login": "sla-e2e-admin", "password": "sla-e2e-login-password"},
)
ticket = request(
    "http://api:8080/internal/bot/v1/tickets",
    payload={"telegram_user_id": 12345, "telegram_chat_id": 12345, "full_name": "SLA test client"},
    token="sla-e2e-bot-token-for-local-compose-tests",
    headers={"Idempotency-Key": str(uuid4())},
    expected=201,
)
ticket_id = UUID(ticket["ticket_id"])

# On this fresh stack reconciliation has no tickets at startup and next runs after 600 seconds.
# Read the persisted metrics before calling the API, which can compute an answer on demand.
engine = create_engine(os.environ["SLA_DB_DSN"].replace("postgresql:", "postgresql+psycopg:", 1))
deadline = monotonic() + 30
while True:
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE analytics_background_svc"))
        row = connection.execute(
            text("""
                SELECT frt_deadline, ttr_deadline FROM public.ticket_sla_metrics
                WHERE ticket_id = :ticket_id
            """),
            {"ticket_id": ticket_id},
        ).one_or_none()
    if row is not None:
        assert row.frt_deadline is not None and row.ttr_deadline >= row.frt_deadline
        break
    assert monotonic() < deadline, f"SLA metrics were not persisted for ticket {ticket_id}"
    sleep(0.5)

url = f"http://proxy:8080/analytics/v1/tickets/{ticket_id}/sla"
assert request(url, token=login["accessToken"])["ticket_id"] == str(ticket_id)
assert request(url, expected=401)["error"]["code"] == "UNAUTHORIZED"
PY
printf 'Passed: Go API login and ticket creation, persisted SLA metrics, authenticated GET and 401 through Nginx\n'
