import asyncio
import os
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import httpx
import pytest
from aio_pika import Message
from aio_pika.abc import AbstractRobustChannel, AbstractRobustQueue
from aio_pika.exceptions import AMQPConnectionError

from broker import rabbitmq_connection


@pytest.fixture
def broker_url() -> str:
    url = os.environ.get("SLA_TEST_AMQP_URL")
    if not url:
        pytest.skip("SLA_TEST_AMQP_URL must point to a dedicated RabbitMQ test broker")
    return url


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


async def round_trip(
    channel: AbstractRobustChannel, queue: AbstractRobustQueue, payload: bytes
) -> None:
    await channel.default_exchange.publish(Message(payload), routing_key=queue.name, timeout=5)
    message = await queue.get(timeout=5)
    assert message is not None
    assert message.body == payload
    await message.ack()


def test_rabbitmq_recovers_after_server_closes_connection(
    broker_url: str, management_url: str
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
            await round_trip(channel, queue, b"after reconnect")

    asyncio.run(check())
