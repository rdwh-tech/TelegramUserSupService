from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

if TYPE_CHECKING:
    from aio_pika.abc import AbstractConnection, AbstractIncomingMessage


MAX_DELIVERY_ATTEMPTS = 5


class InvalidIncomingEvent(ValueError):
    """The delivery cannot be processed, even if it is received again."""


@dataclass(frozen=True)
class EventToApply:
    event_id: UUID
    company_id: UUID
    apply: Callable[[AsyncConnection], Awaitable[None]]


async def consume_events(
    connection: AbstractConnection,
    queue_name: str,
    engine: AsyncEngine,
    decode: Callable[[dict[str, object]], EventToApply | None],
    *,
    prefetch_count: int = 10,
) -> None:
    raise NotImplementedError


async def route_delivery(
    delivery: AbstractIncomingMessage,
    *,
    connection: AbstractConnection,
    queue_name: str,
    process: Callable[[bytes], Awaitable[None]],
) -> None:
    """Settle a delivery after processing its body or sending it to the DLQ."""
    try:
        await process(delivery.body)
    except InvalidIncomingEvent:
        pass
    except Exception:
        history = delivery.headers.get("x-death")
        exhausted = isinstance(history, list) and any(
            isinstance(entry, dict)
            and entry.get("queue") == queue_name
            and entry.get("reason") == "rejected"
            and isinstance(entry.get("count"), int)
            and entry["count"] >= MAX_DELIVERY_ATTEMPTS - 1
            for entry in history
        )
        if not exhausted:
            await delivery.nack(requeue=False)
            return
    else:
        await delivery.ack()
        return

    from aio_pika import DeliveryMode, Message

    # Routing headers from the original message must not redirect this publication.
    headers = {key: value for key, value in delivery.headers.items() if key not in {"CC", "BCC"}}
    dead_letter = Message(
        delivery.body,
        headers=headers,
        delivery_mode=DeliveryMode.PERSISTENT,
        content_type=delivery.content_type,
        content_encoding=delivery.content_encoding,
        correlation_id=delivery.correlation_id,
        message_id=delivery.message_id,
        timestamp=delivery.timestamp,
        type=delivery.type,
    )
    async with connection.channel(publisher_confirms=True, on_return_raises=True) as channel:
        await channel.default_exchange.publish(
            dead_letter, routing_key=f"{queue_name}.dlq", mandatory=True, timeout=5
        )
    await delivery.ack()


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
