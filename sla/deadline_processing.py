from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from deadline_scheduler import next_timer_check
from event_publisher import build_metrics_updated, build_sla_breached, enqueue_sla_events, read_metrics_update_fields
from metrics_persistence import read_ticket_timers, store_ticket_metrics
from working_hours import next_working_start


async def process_ticket_deadline(
    connection: AsyncConnection, ticket_id: UUID, now: datetime, *, company_id: UUID,
) -> datetime | None:
    """Persist metrics and notifications from a scheduled check of a locked ticket."""
    identifiers = {"company_id": company_id, "ticket_id": ticket_id}
    state = await connection.execute(text("""
        SELECT status, cycle_started_at, escalated_at, first_response_at, closed_at,
               escalation_level, policy, schedule, assigned_operator_id,
               frt_breach_notified, ttr_breach_notified
        FROM analytics.ticket_state
        WHERE company_id = :company_id AND ticket_id = :ticket_id
        FOR UPDATE
    """), identifiers)
    ticket = state.mappings().one_or_none()
    if ticket is None or ticket["status"] == "closed" or ticket["closed_at"] is not None:
        return None

    timers = read_ticket_timers(ticket)
    if not timers.schedule.shifts:
        return None

    previous_fields = await read_metrics_update_fields(connection, **identifiers)
    result = timers.calculate(now)
    stored = await store_ticket_metrics(connection, **identifiers, result=result, calculated_at=now)
    if stored:
        frt_new = result.frt.breached and not ticket["frt_breach_notified"]
        ttr_new = result.ttr.breached and not ticket["ttr_breach_notified"]
        breaches: tuple[tuple[Literal["frt", "ttr"], bool, datetime | None], ...] = (
            ("frt", frt_new, result.frt.deadline),
            ("ttr", ttr_new, result.ttr.deadline),
        )
        correlation_id = uuid4()
        breach_events = [
            build_sla_breached(
                **identifiers,
                event_id=uuid4(), correlation_id=correlation_id, metric=metric,
                deadline_at=deadline, breached_at=now,
                assigned_operator_id=ticket["assigned_operator_id"],
                escalation_level=ticket["escalation_level"],
            )
            for metric, newly_breached, deadline in breaches
            if newly_breached and deadline is not None
        ]
        metrics_update = build_metrics_updated(
            **identifiers, event_id=uuid4(), correlation_id=correlation_id, calculated_at=now,
            result=result, previous_fields=previous_fields,
        )
        events = [*breach_events, metrics_update] if metrics_update is not None else breach_events
        await enqueue_sla_events(connection, company_id=company_id, events=events)
        if breach_events:
            await connection.execute(text("""
                UPDATE analytics.ticket_state
                SET frt_breach_notified = frt_breach_notified OR :frt,
                    ttr_breach_notified = ttr_breach_notified OR :ttr
                WHERE company_id = :company_id AND ticket_id = :ticket_id
            """), {**identifiers, "frt": frt_new, "ttr": ttr_new})

    checks = [
        next_timer_check(
            timers.schedule, started_at=timers.started_at, limit_minutes=timers.ttr_limit_minutes, now=now,
        )
    ]
    if timers.first_response_at is None:
        checks.append(next_timer_check(
            timers.schedule, started_at=timers.frt_started_at, limit_minutes=timers.frt_limit_minutes, now=now,
        ))
    next_check = min((check for check in checks if check is not None), default=None)
    if next_check is None:
        return None

    shift_start = next_working_start(timers.schedule, now)
    if shift_start is not None and now < shift_start < next_check:
        return shift_start
    return next_check
