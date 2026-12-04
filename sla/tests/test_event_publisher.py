import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest

from event_publisher import (
    OutgoingSLAEvent,
    build_metrics_updated,
    build_sla_breached,
    publish_sla_event,
)
from sla_math import SLAResult, SLAStatus, TimerResult


EXAMPLES = Path(__file__).resolve().parents[2] / "backend" / "contracts" / "testdata"


@pytest.fixture
def metrics_example() -> dict:
    return json.loads((EXAMPLES / "api_sla_metrics_updated.json").read_bytes())


def event_ids(example: dict) -> dict[str, UUID]:
    return {
        "event_id": UUID(example["event_id"]),
        "company_id": UUID(example["company_id"]),
        "correlation_id": UUID(example["correlation_id"]),
        "ticket_id": UUID(example["payload"]["ticket_id"]),
    }


def example_metrics(example: dict) -> SLAResult:
    payload = example["payload"]
    return SLAResult(
        frt=TimerResult(datetime.fromisoformat(payload["frt_deadline"]), 7.52, 0, False),
        ttr=TimerResult(datetime.fromisoformat(payload["ttr_deadline"]), None, 70, False),
        status=SLAStatus.OK,
    )


def test_metrics_updated_matches_repository_contract(metrics_example: dict) -> None:
    calculated_at = datetime.fromisoformat(metrics_example["occurred_at"])
    result = example_metrics(metrics_example)
    event = build_metrics_updated(
        **event_ids(metrics_example), result=result, calculated_at=calculated_at,
    )

    assert event is not None
    assert event.event_type == "sla.metrics_updated"
    assert event.event_id == UUID(metrics_example["event_id"])
    assert json.loads(event.body) == metrics_example


def test_metrics_update_ignores_a_recheck_without_dashboard_changes(metrics_example: dict) -> None:
    result = example_metrics(metrics_example)
    recalculated = replace(result, ttr=replace(result.ttr, remaining_minutes=69))

    assert build_metrics_updated(
        **event_ids(metrics_example), result=recalculated, previous=result,
        calculated_at=datetime.fromisoformat(metrics_example["occurred_at"]) + timedelta(minutes=1),
    ) is None


@pytest.mark.parametrize("change", ["status", "deadline", "minutes", "breach_flag", "closure"])
def test_metrics_update_is_emitted_for_relevant_changes(metrics_example: dict, change: str) -> None:
    previous = example_metrics(metrics_example)
    changes = {
        "status": replace(previous, status=SLAStatus.WARNING),
        "deadline": replace(previous, frt=replace(previous.frt, deadline=previous.frt.deadline + timedelta(minutes=1))),
        "minutes": replace(previous, frt=replace(previous.frt, actual_minutes=8)),
        "breach_flag": replace(previous, frt=replace(previous.frt, breached=True)),
        "closure": previous,
    }
    event = build_metrics_updated(
        **event_ids(metrics_example), result=changes[change], previous=previous,
        ticket_just_closed=change == "closure",
        calculated_at=datetime.fromisoformat(metrics_example["occurred_at"]),
    )

    assert event is not None


def test_breached_event_matches_repository_contract_and_normalizes_timezone() -> None:
    example = json.loads((EXAMPLES / "api_sla_breached.json").read_bytes())
    deadline = datetime.fromisoformat(example["payload"]["deadline_at"])
    offset = timezone(timedelta(hours=3))

    event = build_sla_breached(
        **event_ids(example), metric="frt", deadline_at=deadline.astimezone(offset),
        breached_at=deadline, assigned_operator_id=None, escalation_level="l1",
    )

    assert event.event_type == "sla.breached"
    assert json.loads(event.body) == example


@pytest.fixture
def publisher_broker_url() -> str:
    url = os.environ.get("SLA_TEST_AMQP_URL")
    if not url:
        pytest.skip("SLA_TEST_AMQP_URL must point to a dedicated RabbitMQ test broker")
    return url


@pytest.mark.parametrize("has_route", [True, False])
def test_publisher_reports_unroutable_messages_and_sets_amqp_metadata(
    publisher_broker_url: str, metrics_example: dict, has_route: bool,
) -> None:
    aio_pika = pytest.importorskip("aio_pika")
    event = OutgoingSLAEvent(
        UUID(metrics_example["event_id"]), UUID(metrics_example["correlation_id"]),
        metrics_example["event_type"], json.dumps(metrics_example).encode(),
    )

    async def check() -> None:
        async with asyncio.timeout(10):
            async with await aio_pika.connect_robust(publisher_broker_url) as connection:
                async with connection.channel() as channel:
                    exchange = await channel.declare_exchange("support.events", "topic", durable=True)
                    if not has_route:
                        with pytest.raises(aio_pika.exceptions.DeliveryError):
                            await publish_sla_event(connection, event)
                        return

                    queue = await channel.declare_queue(exclusive=True)
                    await queue.bind(exchange, routing_key="api.sla.#")
                    await publish_sla_event(connection, event)
                    message = await queue.get(timeout=5)
                    assert message.routing_key == "api.sla.metrics_updated"
                    assert message.content_type == "application/json"
                    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
                    assert message.message_id == metrics_example["event_id"]
                    assert message.type == "sla.metrics_updated"
                    assert message.correlation_id == metrics_example["correlation_id"]
                    assert json.loads(message.body) == metrics_example
                    await message.ack()

    asyncio.run(check())


def test_event_rejects_a_naive_timestamp(metrics_example: dict) -> None:
    with pytest.raises(ValueError, match="timezone"):
        build_metrics_updated(
            **event_ids(metrics_example), result=example_metrics(metrics_example),
            calculated_at=datetime(2026, 12, 4, 10, tzinfo=UTC).replace(tzinfo=None),
        )
