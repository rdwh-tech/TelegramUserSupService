from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from event_processing import process_event_once

if TYPE_CHECKING:
    from aio_pika.abc import AbstractConnection, AbstractIncomingMessage


MAX_DELIVERY_ATTEMPTS = 5
logger = logging.getLogger(__name__)


class InvalidIncomingEvent(ValueError):
    """The delivery cannot be processed, even if it is received again."""


class EventEnvelope(BaseModel):
    event_id: UUID
    event_type: str
    schema_version: int = Field(strict=True, ge=1, le=1)
    occurred_at: AwareDatetime
    company_id: UUID
    correlation_id: UUID
    payload: dict[str, object]

    @field_validator("occurred_at", mode="before")
    @classmethod
    def require_date_time_string(cls, value: object) -> object:
        if not isinstance(value, str) or re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]+)?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})",
            value,
        ) is None:
            raise ValueError("occurred_at must be a date-time string with a UTC offset")
        return value

    @field_validator("company_id")
    @classmethod
    def require_company_id(cls, value: UUID) -> UUID:
        if value.int == 0:
            raise ValueError("company_id must not be empty")
        return value


@dataclass(frozen=True)
class EventToApply:
    event_id: UUID
    company_id: UUID
    apply: Callable[[AsyncConnection], Awaitable[None]]


def decode_event(
    payload: dict[str, object],
    *,
    handlers: Mapping[str, Callable[[AsyncConnection, EventEnvelope], Awaitable[None]]],
) -> EventToApply | None:
    """Validate the shared envelope and select an SLA handler by event type."""
    try:
        envelope = EventEnvelope.model_validate(payload)
    except ValidationError as error:
        raise InvalidIncomingEvent("event envelope failed validation") from error

    handler = handlers.get(envelope.event_type)
    if handler is None:
        return None

    async def apply(connection: AsyncConnection) -> None:
        await handler(connection, envelope)

    return EventToApply(envelope.event_id, envelope.company_id, apply)


async def consume_events(
    connection: AbstractConnection,
    queue_name: str,
    engine: AsyncEngine,
    decode: Callable[[dict[str, object]], EventToApply | None],
    *,
    prefetch_count: int = 10,
) -> None:
    """Consume JSON events using the decoder and handlers supplied by the caller."""
    def reject_constant(token: str) -> NoReturn:
        raise ValueError(f"{token} is not valid JSON")

    async def process(body: bytes) -> None:
        try:
            payload = json.loads(body.decode("utf-8"), parse_constant=reject_constant)
        except (ValueError, RecursionError) as error:
            raise InvalidIncomingEvent("event body must contain valid UTF-8 JSON") from error
        if not isinstance(payload, dict):
            raise InvalidIncomingEvent("event body must be a JSON object")

        event = decode(payload)
        if event is None:
            logger.warning("Ignoring SLA event with no registered handler")
            return
        await process_event_once(engine, event.event_id, event.company_id, event.apply)

    async def dispatch(delivery: AbstractIncomingMessage) -> None:
        await route_delivery(delivery, connection=connection, queue_name=queue_name, process=process)

    await consume_deliveries(connection, queue_name, dispatch, prefetch_count=prefetch_count)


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
                processing = asyncio.create_task(dispatch(delivery))
                try:
                    await asyncio.shield(processing)
                except asyncio.CancelledError:
                    await processing
                    raise
