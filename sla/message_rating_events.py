from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, StrictBool, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from message_processing import MessageForSLA, MessageLine, MessageSender
from rating_processing import TicketRating, decode_ticket_rating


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
    raise NotImplementedError
