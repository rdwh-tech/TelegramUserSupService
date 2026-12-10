from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection

from event_consumer import EventEnvelope, EventToApply, InvalidIncomingEvent, decode_event
from message_rating_events import apply_message_rating_event, decode_message_rating_event
from ticket_events import apply_ticket_event, decode_ticket_event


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
    await apply_ticket_event(connection, operation)


async def _apply_message_or_rating(connection: AsyncConnection, envelope: EventEnvelope) -> None:
    try:
        operation = decode_message_rating_event(
            envelope.event_type, company_id=envelope.company_id, payload=envelope.payload,
        )
    except ValidationError as error:
        raise InvalidIncomingEvent("message or rating payload failed validation") from error

    assert operation is not None, "registered message or rating event must have a decoder"
    await apply_message_rating_event(connection, operation)


_HANDLERS = {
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
