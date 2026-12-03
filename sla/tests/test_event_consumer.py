import asyncio
import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

import event_consumer
from event_consumer import (
    EventEnvelope,
    InvalidIncomingEvent,
    consume_deliveries,
    consume_events,
    decode_event,
    route_delivery,
)


@pytest.fixture
def retry_broker_url() -> str:
    url = os.environ.get("SLA_TEST_AMQP_URL")
    if not url:
        pytest.skip("SLA_TEST_AMQP_URL must point to a dedicated RabbitMQ test broker")
    return url


def test_temporary_failure_retries_four_times_before_dead_lettering(retry_broker_url: str) -> None:
    aio_pika = pytest.importorskip("aio_pika")

    async def check() -> None:
        async with asyncio.timeout(10):
            async with await aio_pika.connect_robust(retry_broker_url) as connection:
                channel = await connection.channel()
                name = f"sla-retry-test-{uuid4()}"
                retry = await channel.declare_queue(
                    f"{name}.retry",
                    exclusive=True,
                    arguments={
                        "x-message-ttl": 25,
                        "x-dead-letter-exchange": "",
                        "x-dead-letter-routing-key": name,
                    },
                )
                queue = await channel.declare_queue(
                    name,
                    exclusive=True,
                    arguments={
                        "x-dead-letter-exchange": "",
                        "x-dead-letter-routing-key": retry.name,
                    },
                )
                dead_letters = await channel.declare_queue(f"{name}.dlq", exclusive=True)
                await channel.default_exchange.publish(
                    aio_pika.Message(b"temporary failure", message_id=name), routing_key=name
                )
                process = AsyncMock(side_effect=RuntimeError("test handler unavailable"))

                async with queue.iterator(no_ack=False) as deliveries:
                    for _ in range(5):
                        delivery = await anext(deliveries)
                        await route_delivery(
                            delivery, connection=connection, queue_name=name, process=process
                        )

                assert process.await_count == 5
                assert await queue.get(fail=False) is None
                assert await retry.get(fail=False) is None
                dead_letter = await dead_letters.get()
                assert dead_letter.body == b"temporary failure"
                assert dead_letter.message_id == name
                assert dead_letter.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
                await dead_letter.ack()

    asyncio.run(check())


@pytest.mark.parametrize("has_dead_letter_queue", [True, False])
def test_malformed_delivery_requires_confirmed_dead_letter_publication(
    retry_broker_url: str, has_dead_letter_queue: bool,
) -> None:
    aio_pika = pytest.importorskip("aio_pika")

    async def check() -> None:
        async with asyncio.timeout(10):
            async with await aio_pika.connect_robust(retry_broker_url) as connection:
                async with connection.channel() as channel:
                    queue = await channel.declare_queue(f"sla-invalid-test-{uuid4()}", exclusive=True)
                    if has_dead_letter_queue:
                        dead_letters = await channel.declare_queue(f"{queue.name}.dlq", exclusive=True)
                    await channel.default_exchange.publish(
                        aio_pika.Message(b"{", content_type="application/json"),
                        routing_key=queue.name,
                    )
                    delivery = await queue.get()
                    process = AsyncMock(side_effect=InvalidIncomingEvent("invalid JSON"))

                    if has_dead_letter_queue:
                        await route_delivery(
                            delivery, connection=connection, queue_name=queue.name, process=process
                        )
                        assert delivery.processed
                        dead_letter = await dead_letters.get()
                        assert dead_letter.body == b"{"
                        assert dead_letter.content_type == "application/json"
                        await dead_letter.ack()
                    else:
                        with pytest.raises(aio_pika.exceptions.DeliveryError):
                            await route_delivery(
                                delivery, connection=connection, queue_name=queue.name, process=process
                            )
                        assert not delivery.processed

                    process.assert_awaited_once_with(b"{")

    asyncio.run(check())


def test_successful_delivery_is_acknowledged_and_ack_failure_propagates() -> None:
    async def check() -> None:
        delivery = AsyncMock()
        delivery.body = b"valid"
        delivery.ack.side_effect = ConnectionError("ack failed")
        connection = AsyncMock()
        process = AsyncMock()

        with pytest.raises(ConnectionError, match="ack failed"):
            await route_delivery(
                delivery, connection=connection, queue_name="analytics.events", process=process
            )

        process.assert_awaited_once_with(b"valid")
        delivery.ack.assert_awaited_once_with()
        delivery.nack.assert_not_called()
        connection.channel.assert_not_called()

    asyncio.run(check())


@pytest.mark.parametrize("body", [b"{", b"[]", b"null", b"\xff", b'{"value":NaN}'])
def test_consumer_rejects_invalid_json_before_calling_decoder(
    body: bytes, monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery = AsyncMock()
    delivery.body = body
    decode = Mock()

    async def deliver_one(_connection, _queue_name, dispatch, **_kwargs) -> None:
        await dispatch(delivery)

    async def check_invalid(message, *, process, **_kwargs) -> None:
        with pytest.raises(InvalidIncomingEvent):
            await process(message.body)

    monkeypatch.setattr(event_consumer, "consume_deliveries", deliver_one)
    route = AsyncMock(side_effect=check_invalid)
    monkeypatch.setattr(event_consumer, "route_delivery", route)

    asyncio.run(consume_events(Mock(), "analytics.events", Mock(), decode))

    route.assert_awaited_once()
    decode.assert_not_called()


def test_consumer_acknowledges_a_json_event_without_a_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery = AsyncMock()
    delivery.body = b'{"kind":"unknown-local-event"}'
    decode = Mock(return_value=None)
    process_event = AsyncMock()

    async def deliver_one(_connection, _queue_name, dispatch, **_kwargs) -> None:
        await dispatch(delivery)

    monkeypatch.setattr(event_consumer, "consume_deliveries", deliver_one)
    monkeypatch.setattr(event_consumer, "process_event_once", process_event, raising=False)

    asyncio.run(consume_events(Mock(), "analytics.events", Mock(), decode))

    decode.assert_called_once_with({"kind": "unknown-local-event"})
    process_event.assert_not_called()
    delivery.ack.assert_awaited_once_with()


@pytest.fixture
def envelope_payload() -> dict[str, object]:
    return {
        "event_id": str(uuid4()),
        "event_type": "ticket.created",
        "schema_version": 1,
        "occurred_at": "2026-12-03T10:15:30+03:00",
        "company_id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "payload": {"future_optional_field": True},
    }


def test_decode_event_dispatches_the_validated_envelope(envelope_payload: dict[str, object]) -> None:
    handler = AsyncMock()
    connection = Mock()
    event = decode_event(
        {**envelope_payload, "future_metadata": {}}, handlers={"ticket.created": handler}
    )

    assert event is not None
    assert str(event.event_id) == envelope_payload["event_id"]
    assert str(event.company_id) == envelope_payload["company_id"]
    asyncio.run(event.apply(connection))

    handler.assert_awaited_once()
    actual_connection, envelope = handler.await_args.args
    assert actual_connection is connection
    assert isinstance(envelope, EventEnvelope)
    assert str(envelope.correlation_id) == envelope_payload["correlation_id"]
    assert envelope.occurred_at == datetime.fromisoformat(envelope_payload["occurred_at"])
    assert envelope.occurred_at.utcoffset() == timedelta(hours=3)
    assert envelope.payload == {"future_optional_field": True}


@pytest.mark.parametrize(
    "field",
    ["event_id", "event_type", "schema_version", "occurred_at", "company_id", "correlation_id", "payload"],
)
def test_decode_event_requires_every_envelope_field(
    envelope_payload: dict[str, object], field: str,
) -> None:
    payload = {key: value for key, value in envelope_payload.items() if key != field}

    with pytest.raises(InvalidIncomingEvent, match="envelope"):
        decode_event(payload, handlers={})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", 2),
        ("schema_version", True),
        ("schema_version", "1"),
        ("schema_version", 1.0),
        ("occurred_at", 1_767_430_000),
        ("occurred_at", "2026-12-03T10:15:30"),
        ("occurred_at", "2026-12-03T10:15Z"),
        ("occurred_at", "2026-02-31T10:15:30Z"),
        ("event_type", 100),
        ("event_id", "not-a-uuid"),
        ("company_id", "00000000-0000-0000-0000-000000000000"),
        ("correlation_id", None),
        ("payload", []),
    ],
)
def test_decode_event_rejects_malformed_envelopes(
    envelope_payload: dict[str, object], field: str, value: object,
) -> None:
    with pytest.raises(InvalidIncomingEvent, match="envelope"):
        decode_event({**envelope_payload, field: value}, handlers={})


def test_decode_event_ignores_unknown_type_after_validation(envelope_payload: dict[str, object]) -> None:
    payload = {**envelope_payload, "event_type": "unregistered.event"}

    assert decode_event(payload, handlers={"ticket.created": AsyncMock()}) is None

    with pytest.raises(InvalidIncomingEvent, match="envelope"):
        decode_event({**payload, "schema_version": 2}, handlers={})


def test_stopping_consumer_finishes_in_progress_delivery_before_closing_channel() -> None:
    async def check() -> None:
        message = Mock()
        deliveries = AsyncMock()
        deliveries.__aenter__.return_value = deliveries
        deliveries.__aiter__.return_value = [message]
        queue = Mock()
        queue.iterator.return_value = deliveries
        channel = AsyncMock()
        channel.__aenter__.return_value = channel
        channel.get_queue.return_value = queue
        connection = Mock()
        connection.channel.return_value = channel
        processing_started = asyncio.Event()
        allow_ack = asyncio.Event()

        async def dispatch(delivery) -> None:
            processing_started.set()
            await allow_ack.wait()
            delivery.ack()

        listener = asyncio.create_task(consume_deliveries(connection, "analytics.events", dispatch))
        try:
            async with asyncio.timeout(3):
                await processing_started.wait()
                listener.cancel()
                await asyncio.sleep(0)
                channel.__aexit__.assert_not_called()
        finally:
            allow_ack.set()
            with pytest.raises(asyncio.CancelledError):
                await listener

        message.ack.assert_called_once_with()
        channel.__aexit__.assert_awaited_once()

    asyncio.run(check())
