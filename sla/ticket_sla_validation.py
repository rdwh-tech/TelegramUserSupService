from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter

_TICKET_ID = TypeAdapter(UUID)
MAX_TICKET_BATCH_SIZE = 200


class _TicketSLABatch(BaseModel):
    ticket_ids: list[UUID] = Field(max_length=MAX_TICKET_BATCH_SIZE)


def parse_ticket_id(value: str) -> UUID:
    """Parse the ticket identifier from a B6 route."""
    return _TICKET_ID.validate_python(value)


def parse_ticket_ids(body: bytes) -> list[UUID]:
    """Parse the identifiers from a B7 JSON request."""
    return _TicketSLABatch.model_validate_json(body).ticket_ids
