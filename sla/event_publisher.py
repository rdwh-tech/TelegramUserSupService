from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from database import company_transaction
from sla_math import SLAResult

if TYPE_CHECKING:
    from aio_pika.abc import AbstractConnection


SLA_EXCHANGE = "support.events"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OutgoingSLAEvent:
    event_id: UUID
    correlation_id: UUID
    event_type: str
    body: bytes


def build_metrics_updated(
    *,
    event_id: UUID,
    company_id: UUID,
    correlation_id: UUID,
    ticket_id: UUID,
    calculated_at: datetime,
    result: SLAResult,
    previous: SLAResult | None = None,
    ticket_just_closed: bool = False,
    previous_fields: Mapping[str, object] | None = None,
) -> OutgoingSLAEvent | None:
    fields = _metrics_fields(result)
    baseline = _metrics_fields(previous) if previous is not None else previous_fields
    if not ticket_just_closed and fields == baseline:
        return None

    return _build_event(
        "sla.metrics_updated",
        event_id=event_id,
        company_id=company_id,
        correlation_id=correlation_id,
        occurred_at=calculated_at,
        payload={
            "ticket_id": str(ticket_id),
            **fields,
            "calculated_at": _timestamp(calculated_at),
        },
    )


async def read_metrics_update_fields(
    connection: AsyncConnection, *, company_id: UUID, ticket_id: UUID,
) -> dict[str, object] | None:
    """Load the fields that were last persisted for the metrics notification."""
    result = await connection.execute(text("""
        SELECT metrics.frt_deadline, metrics.ttr_deadline,
               metrics.actual_frt_minutes, metrics.actual_ttr_minutes,
               metrics.is_frt_breached, metrics.is_ttr_breached, metrics.is_sla_violated, metrics.sla_status
        FROM public.ticket_sla_metrics AS metrics
        JOIN public.tickets AS ticket ON ticket.id = metrics.ticket_id
        WHERE ticket.id = :ticket_id AND ticket.company_id = :company_id
    """), {"company_id": company_id, "ticket_id": ticket_id})
    row = result.mappings().one_or_none()
    if row is None:
        return None

    return {
        **row,
        "frt_deadline": _timestamp(row["frt_deadline"]),
        "ttr_deadline": _timestamp(row["ttr_deadline"]),
        "actual_frt_minutes": _round_minutes(row["actual_frt_minutes"]),
        "actual_ttr_minutes": _round_minutes(row["actual_ttr_minutes"]),
    }


def build_sla_breached(
    *,
    event_id: UUID,
    company_id: UUID,
    correlation_id: UUID,
    ticket_id: UUID,
    metric: Literal["frt", "ttr"],
    deadline_at: datetime,
    breached_at: datetime,
    assigned_operator_id: UUID | None,
    escalation_level: Literal["l1", "l2"],
) -> OutgoingSLAEvent:
    return _build_event(
        "sla.breached",
        event_id=event_id,
        company_id=company_id,
        correlation_id=correlation_id,
        occurred_at=breached_at,
        payload={
            "ticket_id": str(ticket_id),
            "metric": metric,
            "deadline_at": _timestamp(deadline_at),
            "breached_at": _timestamp(breached_at),
            "assigned_operator_id": str(assigned_operator_id) if assigned_operator_id else None,
            "escalation_level": escalation_level,
        },
    )


async def publish_sla_event(connection: AbstractConnection, event: OutgoingSLAEvent) -> None:
    """Wait for RabbitMQ to confirm publication to a bound queue."""
    from aio_pika import DeliveryMode, Message

    message = Message(
        event.body,
        content_type="application/json",
        delivery_mode=DeliveryMode.PERSISTENT,
        message_id=str(event.event_id),
        correlation_id=str(event.correlation_id),
        type=event.event_type,
    )
    async with connection.channel(publisher_confirms=True, on_return_raises=True) as channel:
        exchange = await channel.get_exchange(SLA_EXCHANGE, ensure=False)
        await exchange.publish(message, routing_key=f"api.{event.event_type}", mandatory=True, timeout=5)


async def enqueue_sla_events(
    database: AsyncConnection, *, company_id: UUID, events: Sequence[OutgoingSLAEvent],
) -> None:
    """Insert notifications using the caller's company transaction."""
    if events:
        await database.execute(text("""
            INSERT INTO analytics.sla_outbox (
                company_id, event_id, correlation_id, event_type, body
            ) VALUES (
                :company_id, :event_id, :correlation_id, :event_type, :body
            )
            ON CONFLICT (company_id, event_id) DO NOTHING
        """), [
            {
                "company_id": company_id,
                "event_id": event.event_id,
                "correlation_id": event.correlation_id,
                "event_type": event.event_type,
                "body": event.body,
            }
            for event in events
        ])


async def persist_and_publish_sla_events(
    engine: AsyncEngine,
    connection: AbstractConnection,
    *,
    company_id: UUID,
    prepare: Callable[[AsyncConnection], Awaitable[Sequence[OutgoingSLAEvent]]],
) -> None:
    """Commit the change and its notifications together, then attempt delivery."""
    async with company_transaction(engine, company_id) as database:
        events = await prepare(database)
        await enqueue_sla_events(database, company_id=company_id, events=events)

    for event in events:
        await publish_pending_sla_event(engine, connection, company_id=company_id, event_id=event.event_id)


async def publish_pending_sla_event(
    engine: AsyncEngine,
    connection: AbstractConnection,
    *,
    company_id: UUID,
    event_id: UUID | None = None,
) -> bool:
    """Attempt one due notification in this company, through the normal publisher."""
    publish_error = None
    async with company_transaction(engine, company_id) as database:
        pending = await database.execute(text("""
            SELECT event_id, correlation_id, event_type, body
            FROM analytics.sla_outbox
            WHERE company_id = :company_id
              AND event_id = COALESCE(CAST(:event_id AS uuid), event_id)
              AND published_at IS NULL AND available_at <= CURRENT_TIMESTAMP
            ORDER BY available_at, event_id
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        """), {"company_id": company_id, "event_id": event_id})
        row = pending.mappings().one_or_none()
        if row is None:
            return False

        event = OutgoingSLAEvent(row["event_id"], row["correlation_id"], row["event_type"], row["body"])
        identifiers = {"company_id": company_id, "event_id": event.event_id}
        try:
            await publish_sla_event(connection, event)
        except Exception as error:
            publish_error = error
            await database.execute(text("""
                UPDATE analytics.sla_outbox
                SET attempt_count = attempt_count + 1,
                    available_at = clock_timestamp() + INTERVAL '5 seconds'
                WHERE company_id = :company_id AND event_id = :event_id
            """), identifiers)
        else:
            await database.execute(text("""
                UPDATE analytics.sla_outbox SET published_at = clock_timestamp()
                WHERE company_id = :company_id AND event_id = :event_id
            """), identifiers)

    if publish_error is not None:
        raise publish_error
    return True


async def run_sla_outbox(
    engine: AsyncEngine,
    connection: AbstractConnection,
    list_companies: Callable[[], Awaitable[Sequence[UUID]]],
    *,
    poll_interval: float = 1.0,
    batch_size: int = 20,
    stop_requested: asyncio.Event | None = None,
) -> None:
    """Retry due notifications in bounded batches until the application stops the worker."""
    stop = stop_requested if stop_requested is not None else asyncio.Event()
    while not stop.is_set():
        for company_id in await list_companies():
            try:
                for _ in range(batch_size):
                    if stop.is_set():
                        return
                    if not await publish_pending_sla_event(engine, connection, company_id=company_id):
                        break
            except Exception as error:
                logger.warning("SLA outbox processing failed for company %s (%s)", company_id, type(error).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_interval)
        except TimeoutError:
            continue


@asynccontextmanager
async def running_sla_outbox(
    engine: AsyncEngine,
    connection: AbstractConnection,
    list_companies: Callable[[], Awaitable[Sequence[UUID]]],
    *,
    poll_interval: float = 1.0,
    shutdown_timeout: float = 10.0,
) -> AsyncIterator[None]:
    """Run the worker alongside the application and allow its current publish to finish."""
    stop = asyncio.Event()
    async with asyncio.TaskGroup() as workers:
        worker = workers.create_task(run_sla_outbox(
            engine, connection, list_companies, poll_interval=poll_interval, stop_requested=stop
        ))
        try:
            yield
        finally:
            stop.set()
            _, pending = await asyncio.wait({worker}, timeout=shutdown_timeout)
            if pending:
                worker.cancel()


def _build_event(
    event_type: str,
    *,
    event_id: UUID,
    company_id: UUID,
    correlation_id: UUID,
    occurred_at: datetime,
    payload: dict[str, object],
) -> OutgoingSLAEvent:
    envelope = {
        "event_id": str(event_id),
        "event_type": event_type,
        "schema_version": 1,
        "occurred_at": _timestamp(occurred_at),
        "company_id": str(company_id),
        "correlation_id": str(correlation_id),
        "payload": payload,
    }
    return OutgoingSLAEvent(
        event_id, correlation_id, event_type, json.dumps(envelope, allow_nan=False).encode("utf-8")
    )


def _metrics_fields(result: SLAResult) -> dict[str, object]:
    return {
        "frt_deadline": _timestamp(result.frt.deadline) if result.frt.deadline is not None else None,
        "ttr_deadline": _timestamp(result.ttr.deadline) if result.ttr.deadline is not None else None,
        "actual_frt_minutes": _round_minutes(result.frt.actual_minutes),
        "actual_ttr_minutes": _round_minutes(result.ttr.actual_minutes),
        "is_frt_breached": result.frt.breached,
        "is_ttr_breached": result.ttr.breached,
        "is_sla_violated": result.is_sla_violated,
        "sla_status": result.status.value,
    }


def _round_minutes(minutes: Decimal | float | None) -> float | None:
    if minutes is None:
        return None
    return float(Decimal(str(minutes)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _timestamp(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("event timestamps must include a timezone")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
