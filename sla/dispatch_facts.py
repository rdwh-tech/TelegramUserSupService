import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, ValidationError, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from event_consumer import EventEnvelope, InvalidIncomingEvent

logger = logging.getLogger(__name__)

REASONS = {
    "accepted": {"accept"},
    "skipped": {"skip", "unavailable"},
    "expired": {"timeout"},
    "cancelled": {"mode_change", "staff_change", "unavailable", "invalidated"},
}


class OfferFact(BaseModel):
    offer_id: UUID
    ticket_id: UUID
    operator_id: UUID
    cycle_number: int = Field(strict=True, gt=0, le=2147483647)
    level: Literal["l1", "l2"]
    queued_at: AwareDatetime
    offered_at: AwareDatetime
    resolved_at: AwareDatetime
    outcome: Literal["accepted", "skipped", "expired", "cancelled"]
    reason: str

    @model_validator(mode="after")
    def validate_outcome(self):
        if self.reason not in REASONS[self.outcome]:
            raise ValueError("Invalid dispatch reason")
        if not self.queued_at <= self.offered_at <= self.resolved_at:
            raise ValueError("Invalid offer timeline")
        return self


async def apply_offer(connection: AsyncConnection, envelope: EventEnvelope) -> None:
    try:
        fact = OfferFact.model_validate(envelope.payload)
    except ValidationError as error:
        raise InvalidIncomingEvent("Invalid dispatch fact") from error
    values = {"company_id": envelope.company_id, **fact.model_dump()}
    inserted = await connection.scalar(text("""
        INSERT INTO analytics.dispatch_facts
          (company_id, offer_id, ticket_id, operator_id, cycle_number, level,
           queued_at, offered_at, resolved_at, outcome, reason)
        VALUES (:company_id,:offer_id,:ticket_id,:operator_id,:cycle_number,:level,
                :queued_at,:offered_at,:resolved_at,:outcome,:reason)
        ON CONFLICT (company_id,offer_id) DO NOTHING RETURNING offer_id
    """), values)
    if inserted is None:
        previous = (await connection.execute(text("""
            SELECT * FROM analytics.dispatch_facts
            WHERE company_id=:company_id AND offer_id=:offer_id
        """), values)).mappings().one()
        if dict(previous) != values:
            logger.error("Dispatch fact conflict for company %s offer %s", envelope.company_id, fact.offer_id)
            raise InvalidIncomingEvent("Conflicting offer outcome")


async def report(connection: AsyncConnection, company_id: UUID, start: datetime,
                 end: datetime, operator_id: UUID | None, level: str | None) -> dict:
    # Compute the total from individual observations, never from row medians.
    result = await connection.execute(text("""
        SELECT operator_id, level,
          count(*) FILTER (WHERE outcome='accepted') accepted,
          count(*) FILTER (WHERE outcome='skipped') skipped,
          count(*) FILTER (WHERE outcome='expired') expired,
          count(*) FILTER (WHERE outcome='cancelled') cancelled,
          count(*) FILTER (WHERE outcome='accepted')::float /
             nullif(count(*) FILTER (WHERE outcome<>'cancelled'),0) acceptance_rate,
          percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at-offered_at))
             FILTER (WHERE outcome='accepted') median_accept_seconds,
          percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM resolved_at-queued_at))
             FILTER (WHERE outcome='accepted') median_queue_seconds
        FROM analytics.dispatch_facts
        WHERE company_id=:company AND resolved_at>=:start AND resolved_at<:end
          AND (CAST(:operator AS uuid) IS NULL OR operator_id=:operator)
          AND (CAST(:level AS text) IS NULL OR level=:level)
        GROUP BY GROUPING SETS ((), (operator_id,level))
        ORDER BY operator_id,level
    """), {"company": company_id, "start": start, "end": end, "operator": operator_id, "level": level})
    output = {"rows": []}
    for record in result.mappings():
        stats = dict(record)
        operator = stats.pop("operator_id")
        line = stats.pop("level")
        if operator is None:
            output["total"] = stats
        else:
            output["rows"].append({"operator_id": operator, "level": line, "stats": stats})
    return output
