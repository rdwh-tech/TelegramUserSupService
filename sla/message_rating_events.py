from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, StrictBool, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from message_processing import (
    MessageForSLA,
    MessageLine,
    MessageSender,
    close_client_waits,
    open_client_wait,
    record_first_response,
)
from rating_processing import TicketRating, decode_ticket_rating, record_ticket_rating


@dataclass(frozen=True)
class MessageCreated:
    message_id: UUID
    data: MessageForSLA


type MessageOrRating = MessageCreated | TicketRating


class MessageTicketNotReady(LookupError):
    """A message arrived before the current company has state for its ticket."""


class _MessagePayload(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    message_id: UUID
    ticket_id: UUID
    sender_type: MessageSender
    sender_user_id: UUID | None
    has_text: StrictBool
    has_attachments: StrictBool
    is_first_operator_response: StrictBool
    escalation_level: MessageLine
    created_at: AwareDatetime

    @model_validator(mode="before")
    @classmethod
    def reject_message_content(cls, payload: object) -> object:
        if isinstance(payload, dict) and "content" in payload:
            raise ValueError("message content must not be sent to SLA")
        return payload

    @field_validator("created_at", mode="before")
    @classmethod
    def parse_created_at(cls, value: object) -> datetime:
        if not isinstance(value, str):
            raise ValueError("created_at must be a date-time string")
        return datetime.fromisoformat(value)


def decode_message_rating_event(
    event_type: str, *, company_id: UUID, payload: dict[str, object]
) -> MessageOrRating | None:
    """Validate metadata for the supported messages and customer ratings."""
    if event_type == "ticket.rated":
        return decode_ticket_rating(company_id, payload)
    if event_type != "message.created":
        return None

    event = _MessagePayload.model_validate(payload)
    return MessageCreated(
        message_id=event.message_id,
        data=MessageForSLA(
            company_id=company_id,
            ticket_id=event.ticket_id,
            sender_type=event.sender_type,
            has_text=event.has_text,
            escalation_level=event.escalation_level,
            created_at=event.created_at,
        ),
    )


async def apply_message_rating_event(connection: AsyncConnection, operation: MessageOrRating) -> bool:
    """Apply decoded metadata inside the caller's company transaction."""
    if isinstance(operation, TicketRating):
        return await record_ticket_rating(connection, operation)

    message = operation.data
    if message.sender_type == "system":
        return False

    ticket_exists = await connection.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM analytics.ticket_state
            WHERE company_id = :company_id AND ticket_id = :ticket_id
        )
    """), {"company_id": message.company_id, "ticket_id": message.ticket_id})
    if not ticket_exists:
        raise MessageTicketNotReady("ticket state is missing")

    if message.sender_type == "client":
        return await open_client_wait(connection, message, message_id=operation.message_id)

    recorded_frt = await record_first_response(connection, message)
    closed_waits = await close_client_waits(connection, message)
    return recorded_frt or closed_waits > 0
