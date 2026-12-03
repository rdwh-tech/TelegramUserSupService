from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from aio_pika.abc import AbstractRobustChannel, AbstractRobustConnection
from aio_pika.connection import make_url
from aio_pika.robust_connection import RobustConnection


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
        async with timeout(5):
            await connection.connect(timeout=5)
        yield connection


async def declare_analytics_topology(channel: AbstractRobustChannel) -> None:
    raise NotImplementedError
