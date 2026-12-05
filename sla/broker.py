from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from aio_pika import ExchangeType
from aio_pika.abc import AbstractRobustChannel, AbstractRobustConnection
from aio_pika.connection import make_url
from aio_pika.robust_connection import RobustConnection


EVENTS_EXCHANGE = "support.events"
DEAD_LETTER_EXCHANGE = "support.dlx"
ANALYTICS_QUEUE = "analytics.events"
ANALYTICS_RETRY_QUEUE = "analytics.events.retry"
ANALYTICS_DLQ = "analytics.events.dlq"
MAX_RECONNECT_DELAY = 30


def configure_reconnect_backoff(connection: RobustConnection) -> None:
    initial_delay = min(max(connection.reconnect_interval, 1), MAX_RECONNECT_DELAY)
    connection.reconnect_interval = initial_delay

    def on_close(
        _sender: AbstractRobustConnection, _error: BaseException | None
    ) -> None:
        # aio-pika clears transport before dialing and reports failed dials through close callbacks.
        if connection.transport is None:
            connection.reconnect_interval = min(
                connection.reconnect_interval * 2, MAX_RECONNECT_DELAY
            )

    def on_reconnect(_sender: AbstractRobustConnection) -> None:
        connection.reconnect_interval = initial_delay

    connection.close_callbacks.add(on_close)
    connection.reconnect_callbacks.add(on_reconnect)


@asynccontextmanager
async def rabbitmq_connection(amqp_url: str) -> AsyncIterator[AbstractRobustConnection]:
    try:
        address = urlsplit(amqp_url)
        if address.scheme not in {"amqp", "amqps"} or not address.hostname:
            raise ValueError
        url = make_url(amqp_url)
    except ValueError:
        raise ValueError("RabbitMQ URL must use amqp:// or amqps:// and include a host") from None

    async with RobustConnection(url) as connection:
        configure_reconnect_backoff(connection)
        async with timeout(5):
            await connection.connect(timeout=5)
        yield connection


async def declare_analytics_topology(channel: AbstractRobustChannel) -> None:
    events = await channel.declare_exchange(EVENTS_EXCHANGE, ExchangeType.TOPIC, durable=True)
    dead_letters = await channel.declare_exchange(
        DEAD_LETTER_EXCHANGE, ExchangeType.DIRECT, durable=True
    )
    retry = await channel.declare_queue(
        ANALYTICS_RETRY_QUEUE,
        durable=True,
        arguments={
            "x-message-ttl": 10_000,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": ANALYTICS_QUEUE,
        },
    )
    await retry.bind(dead_letters, routing_key=ANALYTICS_RETRY_QUEUE)
    await channel.declare_queue(ANALYTICS_DLQ, durable=True)
    main = await channel.declare_queue(
        ANALYTICS_QUEUE,
        durable=True,
        arguments={
            "x-dead-letter-exchange": DEAD_LETTER_EXCHANGE,
            "x-dead-letter-routing-key": ANALYTICS_RETRY_QUEUE,
        },
    )
    await main.bind(events, routing_key="analytics.#")
