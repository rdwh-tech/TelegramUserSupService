from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aio_pika.abc import AbstractConnection, AbstractIncomingMessage


class InvalidIncomingEvent(ValueError):
    """The delivery cannot be processed, even if it is received again."""


async def route_delivery(
    delivery: AbstractIncomingMessage,
    *,
    connection: AbstractConnection,
    queue_name: str,
    process: Callable[[bytes], Awaitable[None]],
) -> None:
    raise NotImplementedError


async def consume_deliveries(
    connection: AbstractConnection,
    queue_name: str,
    dispatch: Callable[[AbstractIncomingMessage], Awaitable[None]],
    *,
    prefetch_count: int = 10,
) -> None:
    """Read from an existing queue, leaving acknowledgement to the dispatch handler."""
    async with connection.channel() as channel:
        await channel.set_qos(prefetch_count=prefetch_count)
        queue = await channel.get_queue(queue_name)
        async with queue.iterator(no_ack=False) as deliveries:
            async for delivery in deliveries:
                await dispatch(delivery)
