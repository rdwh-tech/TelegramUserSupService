from datetime import datetime
from typing import TypedDict
from uuid import UUID

from metrics_persistence import TicketTimers
from sla_math import SLAStatus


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


def build_ticket_sla_status(
    ticket_id: UUID,
    escalation_level: str,
    timers: TicketTimers,
    *,
    now: datetime,
) -> TicketSLAStatus:
    """Calculate the current SLA status without writing to the database."""
    raise NotImplementedError
