from datetime import datetime
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class TicketRating(BaseModel):
    company_id: UUID
    ticket_id: UUID
    score: int = Field(strict=True, ge=1, le=5)
    handled_by_operator_id: UUID | None
    rated_at: AwareDatetime

    @field_validator("rated_at", mode="before")
    @classmethod
    def parse_rated_at(cls, value: object) -> datetime:
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        raise ValueError("rated_at must be a date-time string")


def decode_ticket_rating(company_id: UUID, payload: dict[str, object]) -> TicketRating:
    """Validate rating metadata using the company from the event envelope."""
    return TicketRating.model_validate({**payload, "company_id": company_id})


async def record_ticket_rating(connection: AsyncConnection, rating: TicketRating) -> bool:
    """Store the rating attribution once; the score stays in the source ticket rating."""
    inserted = await connection.scalar(text("""
        INSERT INTO analytics.ticket_rating_facts (
            company_id, ticket_id, handled_by_operator_id, rated_at
        ) VALUES (
            :company_id, :ticket_id, :handled_by_operator_id, :rated_at
        )
        ON CONFLICT (company_id, ticket_id) DO NOTHING
        RETURNING ticket_id
    """), {
        "company_id": rating.company_id,
        "ticket_id": rating.ticket_id,
        "handled_by_operator_id": rating.handled_by_operator_id,
        "rated_at": rating.rated_at,
    })
    return inserted is not None
