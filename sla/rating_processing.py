from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncConnection


class TicketRating(BaseModel):
    company_id: UUID
    ticket_id: UUID
    score: int = Field(strict=True, ge=1, le=5)
    handled_by_operator_id: UUID | None
    rated_at: AwareDatetime


def decode_ticket_rating(company_id: UUID, payload: dict[str, object]) -> TicketRating:
    raise NotImplementedError


async def record_ticket_rating(connection: AsyncConnection, rating: TicketRating) -> bool:
    raise NotImplementedError
