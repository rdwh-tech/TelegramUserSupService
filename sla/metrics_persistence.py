from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from sla_math import SLAResult, calculate_sla
from working_hours import WorkingSchedule


@dataclass(frozen=True)
class TicketTimers:
    schedule: WorkingSchedule
    started_at: datetime
    frt_started_at: datetime
    frt_limit_minutes: int
    ttr_limit_minutes: int
    first_response_at: datetime | None
    closed_at: datetime | None

    def calculate(self, now: datetime) -> SLAResult:
        return calculate_sla(
            self.schedule,
            now=now,
            frt_started_at=self.frt_started_at,
            ttr_started_at=self.started_at,
            frt_limit_minutes=self.frt_limit_minutes,
            ttr_limit_minutes=self.ttr_limit_minutes,
            first_response_at=self.first_response_at,
            closed_at=self.closed_at,
        )


def read_ticket_timers(ticket: Mapping[str, Any]) -> TicketTimers:
    """Read both timer configurations from the saved ticket snapshot."""
    snapshot = ticket["schedule"]
    schedule = WorkingSchedule(
        timezone=snapshot["timezone"],
        shifts={
            day["day_of_week"]: (time.fromisoformat(day["start_time"]), time.fromisoformat(day["end_time"]))
            for day in snapshot["days"]
            if day["is_working_day"]
        },
    )
    level = ticket["escalation_level"]
    limits = ticket["policy"][level]
    started_at = ticket["cycle_started_at"]
    frt_started_at = ticket["escalated_at"] if level == "l2" and ticket["escalated_at"] else started_at
    return TicketTimers(
        schedule=schedule,
        started_at=started_at,
        frt_started_at=frt_started_at,
        frt_limit_minutes=limits["frt_limit_minutes"],
        ttr_limit_minutes=limits["ttr_limit_minutes"],
        first_response_at=ticket["first_response_at"],
        closed_at=ticket["closed_at"],
    )


async def recalculate_ticket_metrics(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    ticket_id: UUID,
    calculated_at: datetime,
) -> SLAResult | None:
    """Recalculate and store metrics for a ticket whose schedule yields both deadlines."""
    identifiers = {"company_id": company_id, "ticket_id": ticket_id}
    state = await connection.execute(text("""
        SELECT cycle_started_at, escalated_at, first_response_at, closed_at,
               escalation_level, policy, schedule
        FROM analytics.ticket_state
        WHERE company_id = :company_id AND ticket_id = :ticket_id
        FOR UPDATE
    """), identifiers)
    ticket = state.mappings().one_or_none()
    if ticket is None:
        return None

    result = read_ticket_timers(ticket).calculate(calculated_at)
    stored = await store_ticket_metrics(
        connection, **identifiers, result=result, calculated_at=calculated_at
    )
    return result if stored else None


async def store_ticket_metrics(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    ticket_id: UUID,
    result: SLAResult,
    calculated_at: datetime,
) -> bool:
    """Persist a result with both deadlines inside the caller's company transaction."""
    stored_ticket = await connection.scalar(text("""
        INSERT INTO public.ticket_sla_metrics AS stored (
            ticket_id, frt_deadline, ttr_deadline, actual_frt_minutes, actual_ttr_minutes,
            is_frt_breached, is_ttr_breached, is_sla_violated, sla_status, calculated_at
        )
        SELECT ticket.id, :frt_deadline, :ttr_deadline, :actual_frt_minutes, :actual_ttr_minutes,
               :is_frt_breached, :is_ttr_breached, :is_sla_violated,
               CAST(:sla_status AS public.sla_status), :calculated_at
        FROM public.tickets AS ticket
        WHERE ticket.id = :ticket_id AND ticket.company_id = :company_id
        ON CONFLICT (ticket_id) DO UPDATE SET
            frt_deadline = EXCLUDED.frt_deadline,
            ttr_deadline = EXCLUDED.ttr_deadline,
            actual_frt_minutes = EXCLUDED.actual_frt_minutes,
            actual_ttr_minutes = EXCLUDED.actual_ttr_minutes,
            is_frt_breached = EXCLUDED.is_frt_breached,
            is_ttr_breached = EXCLUDED.is_ttr_breached,
            is_sla_violated = EXCLUDED.is_sla_violated,
            sla_status = EXCLUDED.sla_status,
            calculated_at = EXCLUDED.calculated_at
        WHERE stored.calculated_at IS NULL OR stored.calculated_at <= EXCLUDED.calculated_at
        RETURNING ticket_id
    """), {
        "ticket_id": ticket_id,
        "company_id": company_id,
        "frt_deadline": result.frt.deadline,
        "ttr_deadline": result.ttr.deadline,
        "actual_frt_minutes": result.frt.actual_minutes,
        "actual_ttr_minutes": result.ttr.actual_minutes,
        "is_frt_breached": result.frt.breached,
        "is_ttr_breached": result.ttr.breached,
        "is_sla_violated": result.is_sla_violated,
        "sla_status": result.status.value,
        "calculated_at": calculated_at,
    })
    return stored_ticket is not None
