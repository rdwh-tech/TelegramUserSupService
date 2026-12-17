import json
from dataclasses import dataclass
from datetime import datetime, time
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from sla_math import warning_minutes
from working_hours import WorkingSchedule, add_working_minutes, next_working_start


class TicketStatus(StrEnum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    WAITING_CLIENT = "waiting_client"
    CLOSED = "closed"


class StatusChangeResult(StrEnum):
    APPLIED = "applied"
    STALE = "stale"
    NOT_FOUND = "not_found"


class EscalationLevel(StrEnum):
    L1 = "l1"
    L2 = "l2"


@dataclass(frozen=True)
class TicketCreation:
    company_id: UUID
    ticket_id: UUID
    status: TicketStatus
    escalation_level: EscalationLevel
    created_at: datetime
    occurred_at: datetime
    policy: dict[str, Any]
    schedule: dict[str, Any]


@dataclass(frozen=True)
class TicketStatusChange:
    company_id: UUID
    ticket_id: UUID
    new_status: TicketStatus
    changed_at: datetime
    occurred_at: datetime


@dataclass(frozen=True)
class TicketAssignment:
    company_id: UUID
    ticket_id: UUID
    operator_id: UUID
    escalation_level: EscalationLevel
    assigned_at: datetime


@dataclass(frozen=True)
class TicketEscalation:
    company_id: UUID
    ticket_id: UUID
    escalated_at: datetime


async def apply_ticket_assignment(connection: AsyncConnection, assignment: TicketAssignment) -> bool:
    """Apply the operator assignment to the active cycle within the caller's company."""
    updated = await connection.scalar(text("""
        UPDATE analytics.ticket_state
        SET assigned_operator_id = :operator_id, escalation_level = :line,
            updated_at = CURRENT_TIMESTAMP
        WHERE ticket_id = :ticket_id AND company_id = :company_id
          AND status <> 'closed' AND cycle_started_at <= :assigned_at
          AND (escalated_at IS NULL OR (escalated_at <= :assigned_at AND :line = 'l2'))
        RETURNING ticket_id
    """), {
        "ticket_id": assignment.ticket_id,
        "company_id": assignment.company_id,
        "operator_id": assignment.operator_id,
        "line": assignment.escalation_level.value,
        "assigned_at": assignment.assigned_at,
    })
    return updated is not None


async def apply_ticket_escalation(connection: AsyncConnection, escalation: TicketEscalation) -> bool:
    """Escalate the active cycle and recalculate both timers with second-line limits."""
    identifiers = {"ticket_id": escalation.ticket_id, "company_id": escalation.company_id}
    result = await connection.execute(text("""
        SELECT cycle_started_at, first_response_at, policy, schedule
        FROM analytics.ticket_state
        WHERE ticket_id = :ticket_id AND company_id = :company_id
          AND status <> 'closed' AND cycle_started_at <= :escalated_at
          AND escalated_at IS NULL
        FOR UPDATE
    """), {**identifiers, "escalated_at": escalation.escalated_at})
    ticket = result.mappings().one_or_none()
    if ticket is None:
        return False

    first_response_at = ticket["first_response_at"]
    if first_response_at is not None and first_response_at < escalation.escalated_at:
        first_response_at = None

    timing = calculate_ticket_timing(
        ticket["schedule"], ticket["policy"][EscalationLevel.L2],
        frt_started_at=escalation.escalated_at,
        ttr_started_at=ticket["cycle_started_at"],
        as_of=escalation.escalated_at,
        first_response_at=first_response_at,
    )
    await connection.execute(text("""
        UPDATE analytics.ticket_state
        SET escalation_level = 'l2', escalated_at = :escalated_at,
            assigned_operator_id = CASE WHEN escalation_level = 'l2' THEN assigned_operator_id END,
            first_response_at = :first_response_at, frt_deadline = :frt_deadline,
            ttr_deadline = :ttr_deadline, next_check_at = :next_check_at,
            updated_at = CURRENT_TIMESTAMP
        WHERE ticket_id = :ticket_id AND company_id = :company_id
    """), {
        **identifiers,
        **timing,
        "escalated_at": escalation.escalated_at,
        "first_response_at": first_response_at,
    })
    return True


async def apply_ticket_creation(connection: AsyncConnection, creation: TicketCreation) -> bool:
    """Create the first SLA cycle while preserving any existing ticket state."""
    timing = _initial_timing(
        creation.schedule, creation.policy[creation.escalation_level], creation.created_at
    )
    if creation.status == TicketStatus.CLOSED:
        timing["next_check_at"] = None

    inserted = await connection.scalar(text("""
        INSERT INTO analytics.ticket_state (
            ticket_id, company_id, status, escalation_level, cycle_started_at, policy,
            schedule, last_status_event_at, frt_deadline, ttr_deadline, next_check_at
        ) VALUES (
            :ticket_id, :company_id, :status, :escalation_level, :created_at,
            CAST(:policy AS jsonb), CAST(:schedule AS jsonb), :occurred_at,
            :frt_deadline, :ttr_deadline, :next_check_at
        )
        ON CONFLICT (ticket_id) DO NOTHING
        RETURNING ticket_id
    """), {
        "ticket_id": creation.ticket_id,
        "company_id": creation.company_id,
        "status": creation.status.value,
        "escalation_level": creation.escalation_level.value,
        "created_at": creation.created_at,
        "occurred_at": creation.occurred_at,
        "policy": json.dumps(creation.policy),
        "schedule": json.dumps(creation.schedule),
        **timing,
    })
    return inserted is not None


def _initial_timing(
    saved_schedule: dict[str, Any], limits: dict[str, int], started_at: datetime
) -> dict[str, datetime | None]:
    return calculate_ticket_timing(
        saved_schedule, limits,
        frt_started_at=started_at, ttr_started_at=started_at, as_of=started_at,
    )


def calculate_ticket_timing(
    saved_schedule: dict[str, Any], limits: dict[str, int],
    *, frt_started_at: datetime, ttr_started_at: datetime, as_of: datetime,
    first_response_at: datetime | None = None,
) -> dict[str, datetime | None]:
    shifts = {
        day["day_of_week"]: (time.fromisoformat(day["start_time"]), time.fromisoformat(day["end_time"]))
        for day in saved_schedule["days"]
        if day["is_working_day"]
    }
    schedule = WorkingSchedule(timezone=saved_schedule["timezone"], shifts=shifts)
    frt_minutes = limits["frt_limit_minutes"]
    ttr_minutes = limits["ttr_limit_minutes"]
    next_check_at = next_working_start(schedule, as_of)
    if next_check_at == as_of:
        warning_times = [add_working_minutes(schedule, ttr_started_at, warning_minutes(ttr_minutes))]
        if first_response_at is None:
            warning_times.append(add_working_minutes(schedule, frt_started_at, warning_minutes(frt_minutes)))
        next_warning = min((warning for warning in warning_times if warning is not None), default=as_of)
        next_check_at = max(as_of, next_warning)

    return {
        "frt_deadline": add_working_minutes(schedule, frt_started_at, frt_minutes),
        "ttr_deadline": add_working_minutes(schedule, ttr_started_at, ttr_minutes),
        "next_check_at": next_check_at,
    }


async def apply_status_change(
    connection: AsyncConnection, change: TicketStatusChange
) -> StatusChangeResult:
    """Apply a status change within the caller's company transaction."""
    identifiers = {"ticket_id": change.ticket_id, "company_id": change.company_id}
    result = await connection.execute(text("""
        SELECT status, last_status_event_at, policy, schedule
        FROM analytics.ticket_state
        WHERE ticket_id = :ticket_id AND company_id = :company_id
        FOR UPDATE
    """), identifiers)
    ticket = result.mappings().one_or_none()
    if ticket is None:
        return StatusChangeResult.NOT_FOUND
    if change.occurred_at < ticket["last_status_event_at"]:
        return StatusChangeResult.STALE

    timestamps = {"changed_at": change.changed_at, "occurred_at": change.occurred_at}
    if ticket["status"] == TicketStatus.CLOSED and change.new_status == TicketStatus.NEW:
        timing = _initial_timing(ticket["schedule"], ticket["policy"][EscalationLevel.L1], change.changed_at)
        await connection.execute(text("""
            UPDATE analytics.ticket_state
            SET status = 'new', escalation_level = 'l1', assigned_operator_id = NULL,
                escalated_at = NULL, first_response_at = NULL, closed_at = NULL,
                frt_breach_notified = FALSE, ttr_breach_notified = FALSE,
                cycle_started_at = :changed_at, frt_deadline = :frt_deadline,
                ttr_deadline = :ttr_deadline, next_check_at = :next_check_at,
                last_status_event_at = :occurred_at, updated_at = CURRENT_TIMESTAMP
            WHERE ticket_id = :ticket_id AND company_id = :company_id
        """), {**identifiers, **timestamps, **timing})
    else:
        await connection.execute(text("""
            UPDATE analytics.ticket_state
            SET status = :status,
                closed_at = CASE WHEN :status = 'closed'
                                 THEN COALESCE(closed_at, :changed_at) ELSE closed_at END,
                next_check_at = CASE WHEN :status = 'closed' THEN NULL ELSE next_check_at END,
                last_status_event_at = :occurred_at, updated_at = CURRENT_TIMESTAMP
            WHERE ticket_id = :ticket_id AND company_id = :company_id
        """), {**identifiers, **timestamps, "status": change.new_status.value})
    return StatusChangeResult.APPLIED
