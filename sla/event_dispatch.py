from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection

from dispatch_facts import apply_offer
from event_consumer import EventEnvelope, EventToApply, InvalidIncomingEvent, decode_event
from event_publisher import build_metrics_updated, enqueue_sla_events, read_metrics_update_fields
from message_rating_events import MessageCreated, apply_message_rating_event, decode_message_rating_event
from metrics_persistence import recalculate_ticket_metrics
from sla_math import SLAResult
from ticket_events import apply_ticket_event, decode_ticket_event


async def _enqueue_metrics_update(
    connection: AsyncConnection, *, envelope: EventEnvelope, ticket_id: UUID,
    calculated_at: datetime, result: SLAResult, previous_fields: Mapping[str, object] | None,
) -> None:
    """Add a metrics notification to the outbox if public fields changed."""
    event = build_metrics_updated(
        event_id=uuid4(), company_id=envelope.company_id, correlation_id=envelope.correlation_id,
        ticket_id=ticket_id, calculated_at=calculated_at, result=result, previous_fields=previous_fields,
    )
    if event is not None:
        await enqueue_sla_events(connection, company_id=envelope.company_id, events=[event])


async def _refresh_event_metrics(connection: AsyncConnection, *, envelope: EventEnvelope, ticket_id: UUID) -> None:
    """Persist the current metrics inside the transaction that applied the event."""
    previous_fields = await read_metrics_update_fields(
        connection, company_id=envelope.company_id, ticket_id=ticket_id,
    )
    calculated_at = datetime.now(UTC)
    result = await recalculate_ticket_metrics(
        connection,
        company_id=envelope.company_id,
        ticket_id=ticket_id,
        calculated_at=calculated_at,
    )
    if result is not None:
        await _enqueue_metrics_update(
            connection, envelope=envelope, ticket_id=ticket_id,
            calculated_at=calculated_at, result=result, previous_fields=previous_fields,
        )


async def _apply_ticket_event(connection: AsyncConnection, envelope: EventEnvelope) -> None:
    try:
        operation = decode_ticket_event(
            envelope.event_type,
            company_id=envelope.company_id,
            occurred_at=envelope.occurred_at,
            payload=envelope.payload,
        )
    except ValidationError as error:
        raise InvalidIncomingEvent("ticket event payload failed validation") from error

    assert operation is not None, "registered ticket event must have a decoder"
    if await apply_ticket_event(connection, operation):
        await _refresh_event_metrics(connection, envelope=envelope, ticket_id=operation.ticket_id)


async def _apply_message_or_rating(connection: AsyncConnection, envelope: EventEnvelope) -> None:
    try:
        operation = decode_message_rating_event(
            envelope.event_type, company_id=envelope.company_id, payload=envelope.payload,
        )
    except ValidationError as error:
        raise InvalidIncomingEvent("message or rating payload failed validation") from error

    assert operation is not None, "registered message or rating event must have a decoder"
    applied = await apply_message_rating_event(connection, operation)
    if applied and isinstance(operation, MessageCreated):
        await _refresh_event_metrics(
            connection, envelope=envelope, ticket_id=operation.data.ticket_id,
        )


_HANDLERS = {
    "dispatch.offer_resolved": apply_offer,
    "ticket.created": _apply_ticket_event,
    "ticket.status_changed": _apply_ticket_event,
    "ticket.assigned": _apply_ticket_event,
    "ticket.escalated": _apply_ticket_event,
    "message.created": _apply_message_or_rating,
    "ticket.rated": _apply_message_or_rating,
}


def decode_sla_event(payload: dict[str, object]) -> EventToApply | None:
    """Resolve an incoming envelope to the SLA operation to run."""
    return decode_event(payload, handlers=_HANDLERS)
