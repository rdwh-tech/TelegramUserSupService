#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "$0")/../.." && pwd)"
project="sla-compose-test-$(date +%s)-$$-$RANDOM"
compose=(docker compose --env-file /dev/null --project-name "$project" --file "$repo_dir/docker-compose.yml")
export POSTGRES_USER=sla_compose_test_admin
export POSTGRES_PASSWORD=sla-compose-test-admin
export POSTGRES_DB=sla_compose_test
export RABBITMQ_USER=sla_compose_test_broker
export RABBITMQ_PASSWORD=sla-compose-test-broker
export REDIS_PASSWORD=sla-compose-test-redis
export SECRET=sla-compose-test-jwt
export SLA_DB_PASSWORD='test+s!a%:@/password'
export SLA_BACKGROUND_ENABLED=true
unset SLA_AMQP_URL

cleanup() {
    local status=$?
    if (( status != 0 )); then
        "${compose[@]}" ps --all
        "${compose[@]}" logs --no-color sla-db-setup sla-migrate sla || true
    fi
    "${compose[@]}" down --volumes >/dev/null 2>&1 || true
    exit "$status"
}
trap cleanup EXIT

"${compose[@]}" up --detach --build --wait --wait-timeout 90 sla

for migration in migrate sla-db-setup sla-migrate; do
    container="$("${compose[@]}" ps --all --quiet "$migration")"
    [[ "$(docker inspect --format '{{.State.Status}}:{{.State.ExitCode}}' "$container")" == exited:0 ]]
done
printf 'Passed: backend migrations, SLA login setup and SLA migrations completed in Compose\n'

schema="$("${compose[@]}" exec -T postgres psql -X -Atq -v ON_ERROR_STOP=1 \
    -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "
        SELECT count(*) = 1 AND to_regclass('analytics.sla_outbox') IS NOT NULL
        FROM analytics.alembic_version
    ")"
[[ "$schema" == t ]]
printf 'Passed: analytics migrations created the schema and outbox\n'

"${compose[@]}" exec -T sla python -c '
import json
from urllib.request import urlopen

with urlopen("http://127.0.0.1:8090/ready", timeout=5) as response:
    assert json.load(response) == {"status": "ok"}
'
printf 'Passed: SLA readiness verified PostgreSQL and RabbitMQ\n'
