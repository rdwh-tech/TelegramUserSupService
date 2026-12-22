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
export SLA_AMQP_PASSWORD='test+s!a%:@/broker'
export SLA_BACKGROUND_ENABLED=true
unset SLA_AMQP_URL

cleanup() {
    local status=$?
    if (( status != 0 )); then
        "${compose[@]}" ps --all
        "${compose[@]}" logs --no-color sla-db-setup sla-migrate sla-broker-setup sla || true
    fi
    "${compose[@]}" down --volumes >/dev/null 2>&1 || true
    exit "$status"
}
trap cleanup EXIT

"${compose[@]}" up --detach --build --wait --wait-timeout 90 sla

"${compose[@]}" exec -T rabbitmq wget -q -T 2 -O /dev/null http://127.0.0.1:15672/
printf "Passed: RabbitMQ management listener is available\n"

for migration in migrate sla-db-setup sla-migrate sla-broker-setup; do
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

"${compose[@]}" run --rm --no-deps sla-broker-setup
printf 'Passed: RabbitMQ user setup is repeatable\n'

"${compose[@]}" exec -T sla python -m compose_entrypoint python - <<'PY'
import asyncio
import os
from urllib.parse import urlsplit

from aio_pika import Message
from aiormq.exceptions import ChannelAccessRefused

from broker import ANALYTICS_QUEUE, EVENTS_EXCHANGE, rabbitmq_connection


async def check_permissions():
    url = os.environ["SLA_AMQP_URL"]
    assert urlsplit(url).username == "analytics"
    assert "RABBITMQ_PASSWORD" not in os.environ

    async with rabbitmq_connection(url) as connection:
        async with connection.channel() as channel:
            queue = await channel.get_queue(ANALYTICS_QUEUE)
            assert await queue.get(fail=False) is None
            exchange = await channel.get_exchange(EVENTS_EXCHANGE)
            await exchange.publish(Message(b"test"), routing_key="api.sla.metrics_updated", mandatory=False)

        try:
            async with connection.channel() as channel:
                exchange = await channel.get_exchange(EVENTS_EXCHANGE)
                await exchange.publish(Message(b"test"), routing_key="analytics.ticket.created", mandatory=False)
        except ChannelAccessRefused:
            pass
        else:
            raise AssertionError("SLA login may publish an incoming analytics event")

        try:
            async with connection.channel() as channel:
                await channel.declare_queue("unrelated.queue")
        except ChannelAccessRefused:
            pass
        else:
            raise AssertionError("SLA login may configure an unrelated queue")


asyncio.run(check_permissions())
PY
printf 'Passed: SLA uses its own RabbitMQ login with restricted routing and resource permissions\n'
