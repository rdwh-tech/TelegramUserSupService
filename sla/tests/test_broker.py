import asyncio
import os
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import httpx
import pytest
from aio_pika import Message
from aio_pika.abc import AbstractRobustChannel, AbstractRobustQueue
from aio_pika.abc import UnderlayConnection
from aio_pika.connection import make_url
from aio_pika.exceptions import AMQPConnectionError
from aio_pika.robust_connection import RobustConnection

from broker import configure_reconnect_backoff, declare_analytics_topology, rabbitmq_connection


@pytest.fixture
def management_url() -> str:
    url = os.environ.get("SLA_TEST_RABBITMQ_MANAGEMENT_URL")
    if not url:
        pytest.skip("SLA_TEST_RABBITMQ_MANAGEMENT_URL is required to close the test connection")
    return url


@pytest.mark.parametrize("url", ["", "http://rabbitmq:5672/", "amqp:///"])
def test_rabbitmq_rejects_invalid_urls(url: str) -> None:
    async def check() -> None:
        with pytest.raises(ValueError, match="RabbitMQ URL"):
            async with rabbitmq_connection(url):
                pytest.fail("invalid broker URL opened a connection")

    asyncio.run(check())


@pytest.mark.parametrize("fail", [False, True])
def test_rabbitmq_closes_connection_when_scope_ends(broker_url: str, fail: bool) -> None:
    async def check() -> None:
        async def open_connection() -> None:
            nonlocal connection
            async with rabbitmq_connection(broker_url) as connection:
                assert connection.connected.is_set()
                assert not connection.is_closed
                if fail:
                    raise ValueError("abort the test operation")

        connection = None
        if fail:
            with pytest.raises(ValueError, match="abort the test operation"):
                await open_connection()
        else:
            await open_connection()
        assert connection is not None
        assert connection.is_closed

    asyncio.run(check())


def test_rabbitmq_rejects_incorrect_credentials(broker_url: str) -> None:
    parts = urlsplit(broker_url)
    invalid = parts._replace(netloc=f"{parts.username}:invalid-sla-test-password@{parts.hostname}:{parts.port}")

    async def check() -> None:
        with pytest.raises(AMQPConnectionError):
            async with rabbitmq_connection(urlunsplit(invalid)):
                pytest.fail("invalid credentials opened a connection")

    asyncio.run(check())


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", [5, 10, 20, 30, 30]),
        ("?reconnect_interval=1", [1, 2, 4, 8, 16]),
        ("?reconnect_interval=0", [1, 2, 4, 8, 16]),
        ("?reconnect_interval=60", [30, 30, 30, 30, 30]),
    ],
)
def test_reconnect_backoff_grows_has_a_limit_and_resets(
    query: str, expected: list[int]
) -> None:
    async def check() -> None:
        async with RobustConnection(make_url(f"amqp://rabbitmq/{query}")) as connection:
            configure_reconnect_backoff(connection)
            delays = [connection.reconnect_interval]
            for _ in range(4):
                await connection.close_callbacks(AMQPConnectionError("test failure"))
                delays.append(connection.reconnect_interval)

            assert delays == expected

            await connection.reconnect_callbacks()
            assert connection.reconnect_interval == expected[0]

    asyncio.run(check())


def test_analytics_topology_can_be_declared_twice_and_routes_only_analytics(
    broker_url: str,
) -> None:
    async def check() -> None:
        async with rabbitmq_connection(broker_url) as connection:
            channel = await connection.channel()
            await declare_analytics_topology(channel)
            await declare_analytics_topology(channel)

            events = await channel.get_exchange("support.events")
            queue = await channel.get_queue("analytics.events")
            await events.publish(Message(b"ignored"), routing_key="api.sla.breached", mandatory=False)
            await events.publish(Message(b"selected"), routing_key="analytics.ticket.created")

            message = await queue.get(timeout=5)
            assert message.body == b"selected"
            await message.ack()
            assert await queue.get(fail=False, timeout=5) is None

    asyncio.run(check())


def test_rejected_event_returns_from_retry_queue_after_ten_seconds(broker_url: str) -> None:
    async def check() -> None:
        async with rabbitmq_connection(broker_url) as connection:
            channel = await connection.channel()
            await declare_analytics_topology(channel)
            events = await channel.get_exchange("support.events")
            queue = await channel.get_queue("analytics.events")

            await events.publish(Message(b"retry me"), routing_key="analytics.ticket.created")
            original = await queue.get(timeout=5)
            async with queue.iterator() as messages:
                rejected_at = asyncio.get_running_loop().time()
                await original.nack(requeue=False)
                retried = await asyncio.wait_for(anext(messages), timeout=20)

            assert asyncio.get_running_loop().time() - rejected_at >= 9.5
            assert retried.body == b"retry me"
            assert retried.headers["x-death"][0]["queue"] == "analytics.events.retry"
            assert retried.headers["x-death"][0]["reason"] == "expired"
            await retried.ack()

    asyncio.run(check())


def test_analytics_dead_letter_queue_accepts_failed_events(broker_url: str) -> None:
    async def check() -> None:
        async with rabbitmq_connection(broker_url) as connection:
            channel = await connection.channel()
            await declare_analytics_topology(channel)
            queue = await channel.get_queue("analytics.events.dlq")
            await round_trip(channel, queue, b"failed event")

    asyncio.run(check())


async def round_trip(
    channel: AbstractRobustChannel, queue: AbstractRobustQueue, payload: bytes
) -> None:
    await channel.default_exchange.publish(Message(payload), routing_key=queue.name, timeout=5)
    message = await queue.get(timeout=5)
    assert message is not None
    assert message.body == payload
    await message.ack()


def test_rabbitmq_recovers_after_server_closes_connection(
    broker_url: str, management_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = urlsplit(broker_url)
    name = f"sla-reconnect-test-{uuid4()}"
    query = dict(parse_qsl(parts.query))
    query.update(name=name, reconnect_interval="1")
    named_url = urlunsplit(parts._replace(query=urlencode(query)))

    async def check() -> None:
        async with rabbitmq_connection(named_url) as connection:
            channel = await connection.channel()
            queue = await channel.declare_queue(name, exclusive=True)
            await round_trip(channel, queue, b"before disconnect")
            recovered = asyncio.Event()
            connection.reconnect_callbacks.add(lambda _: recovered.set())
            attempt_times: list[float] = []
            connect = UnderlayConnection.make_connection

            async def fail_first_two_attempts(*args, **kwargs):
                attempt_times.append(asyncio.get_running_loop().time())
                if len(attempt_times) <= 2:
                    raise AMQPConnectionError("temporary test outage")
                return await connect(*args, **kwargs)

            monkeypatch.setattr(UnderlayConnection, "make_connection", fail_first_two_attempts)

            async with httpx.AsyncClient(
                base_url=management_url, auth=(parts.username, parts.password), timeout=5
            ) as admin:
                async with asyncio.timeout(10):
                    while True:
                        response = await admin.get("/api/connections")
                        response.raise_for_status()
                        matches = [
                            item["name"] for item in response.json()
                            if item.get("client_properties", {}).get("connection_name") == name
                        ]
                        if matches:
                            break
                        await asyncio.sleep(0.1)
                response = await admin.delete(f"/api/connections/{quote(matches[0], safe='')}")
                response.raise_for_status()

            await asyncio.wait_for(recovered.wait(), timeout=12)
            assert len(attempt_times) == 3
            assert attempt_times[1] - attempt_times[0] >= 1.9
            assert attempt_times[2] - attempt_times[1] >= 3.9
            assert connection.reconnect_interval == 1
            await round_trip(channel, queue, b"after reconnect")

    asyncio.run(check())
