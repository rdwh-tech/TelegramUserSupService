from datetime import UTC, datetime
from typing import TypedDict
from uuid import UUID

from metrics_persistence import TicketTimers
from sla_math import SLAStatus, TimerResult
from working_hours import next_working_start


class TimerStatus(TypedDict):
    limit_minutes: int
    deadline_at: datetime | None
    remaining_working_minutes: float | None
    actual_minutes: float | None
    is_breached: bool


class TicketSLAStatus(TypedDict):
    ticket_id: UUID
    escalation_level: str
    sla_status: SLAStatus
    is_paused: bool
    frt: TimerStatus
    ttr: TimerStatus
    calculated_at: datetime


def _timer_status(result: TimerResult, limit_minutes: int, *, active: bool) -> TimerStatus:
    return {
        "limit_minutes": limit_minutes,
        "deadline_at": result.deadline,
        "remaining_working_minutes": result.remaining_minutes if active else None,
        "actual_minutes": result.actual_minutes,
        "is_breached": result.breached,
    }


def build_ticket_sla_status(
    ticket_id: UUID,
    escalation_level: str,
    timers: TicketTimers,
    *,
    now: datetime,
) -> TicketSLAStatus:
    """Calculate the current SLA status without writing to the database."""
    result = timers.calculate(now)
    now_utc = now.astimezone(UTC)
    open_ticket = timers.closed_at is None
    return {
        "ticket_id": ticket_id,
        "escalation_level": escalation_level,
        "sla_status": result.status,
        "is_paused": open_ticket and next_working_start(timers.schedule, now_utc) != now_utc,
        "frt": _timer_status(
            result.frt, timers.frt_limit_minutes, active=open_ticket and timers.first_response_at is None,
        ),
        "ttr": _timer_status(result.ttr, timers.ttr_limit_minutes, active=open_ticket),
        "calculated_at": now_utc,
    }
