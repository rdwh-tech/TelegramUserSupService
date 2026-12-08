import json
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from metrics_persistence import recalculate_ticket_metrics
from reconciliation import ReconciliationCandidate
from ticket_state import EscalationLevel, TicketStatus, calculate_ticket_timing


async def restore_missing_ticket_state(
    connection: AsyncConnection,
    candidate: ReconciliationCandidate,
    *,
    company_id: UUID,
    calculated_at: datetime,
) -> None:
    """Restore a missing SLA state from the authoritative current cycle."""
    identifiers = {"company_id": company_id, "ticket_id": candidate.ticket_id}
    result = await connection.execute(text("""
        SELECT ticket.status, ticket.escalation_level, ticket.assigned_operator_id,
               cycle.started_at, cycle.escalated_at, cycle.first_response_at, cycle.closed_at,
               COALESCE(NULLIF(version.schedule, '[]'::jsonb), (
                   SELECT jsonb_agg(jsonb_build_object(
                       'day_of_week', day.day_of_week,
                       'is_working_day', day.is_working_day,
                       'start_time', day.start_time,
                       'end_time', day.end_time,
                       'timezone', day.timezone
                   ) ORDER BY day.day_of_week)
                   FROM public.company_schedules AS day WHERE day.company_id = ticket.company_id
               ), '[]'::jsonb) AS schedule_days,
               GREATEST(cycle.started_at, (
                   SELECT max(history.created_at)
                   FROM public.ticket_status_history AS history
                   WHERE history.ticket_id = ticket.id
               )) AS last_status_event_at,
               jsonb_build_object(
                   'policy_id', policy.id, 'version', policy.version,
                   'l1', jsonb_build_object(
                       'frt_limit_minutes', policy.frt_limit_minutes_l1,
                       'ttr_limit_minutes', policy.ttr_limit_minutes_l1,
                       'art_limit_minutes', policy.art_limit_minutes_l1
                   ),
                   'l2', jsonb_build_object(
                       'frt_limit_minutes', policy.frt_limit_minutes_l2,
                       'ttr_limit_minutes', policy.ttr_limit_minutes_l2,
                       'art_limit_minutes', policy.art_limit_minutes_l2
                   )
               ) AS policy
        FROM public.tickets AS ticket
        JOIN public.ticket_cycles AS cycle
          ON cycle.ticket_id = ticket.id AND cycle.cycle_number = ticket.current_cycle_number
        JOIN public.company_sla_policies AS policy
          ON policy.id = cycle.sla_policy_id AND policy.company_id = ticket.company_id
        LEFT JOIN public.company_schedule_versions AS version
          ON version.id = cycle.schedule_version_id AND version.company_id = ticket.company_id
        WHERE ticket.id = :ticket_id AND ticket.company_id = :company_id
          AND NOT EXISTS (
              SELECT 1 FROM analytics.ticket_state AS existing
              WHERE existing.ticket_id = ticket.id AND existing.company_id = ticket.company_id
          )
    """), identifiers)
    ticket = result.mappings().one_or_none()
    if ticket is None:
        return

    days = ticket["schedule_days"]
    schedule = {
        "timezone": days[0]["timezone"] if days else "Europe/Moscow",
        "days": [{field: value for field, value in day.items() if field != "timezone"} for day in days],
    }
    level = EscalationLevel(ticket["escalation_level"])
    policy = ticket["policy"]
    limits = policy[level]
    timer_limits = (limits["frt_limit_minutes"], limits["ttr_limit_minutes"])
    if any(not isinstance(limit, int) or limit <= 0 for limit in timer_limits):
        raise ValueError(f"Ticket {candidate.ticket_id} has invalid SLA timer limits")

    cycle_started_at = ticket["started_at"]
    escalated_at = ticket["escalated_at"]
    frt_started_at = cycle_started_at
    if level is EscalationLevel.L2 and escalated_at is not None:
        frt_started_at = escalated_at
    first_response_at = ticket["first_response_at"]
    if first_response_at is not None and first_response_at < frt_started_at:
        first_response_at = None
    timing = calculate_ticket_timing(
        schedule, limits, frt_started_at=frt_started_at, ttr_started_at=cycle_started_at,
        as_of=calculated_at, first_response_at=first_response_at,
    )
    if ticket["status"] == TicketStatus.CLOSED:
        timing["next_check_at"] = None

    inserted = await connection.scalar(text("""
        INSERT INTO analytics.ticket_state (
            ticket_id, company_id, status, escalation_level, assigned_operator_id,
            cycle_started_at, escalated_at, first_response_at, closed_at, policy,
            schedule, last_status_event_at, frt_deadline, ttr_deadline, next_check_at
        ) VALUES (
            :ticket_id, :company_id, :status, :escalation_level, :assigned_operator_id,
            :cycle_started_at, :escalated_at, :first_response_at, :closed_at, CAST(:policy AS jsonb),
            CAST(:schedule AS jsonb), :last_status_event_at, :frt_deadline, :ttr_deadline, :next_check_at
        )
        ON CONFLICT (ticket_id) DO NOTHING
        RETURNING ticket_id
    """), {
        **identifiers,
        **timing,
        "status": ticket["status"],
        "escalation_level": level.value,
        "assigned_operator_id": ticket["assigned_operator_id"],
        "cycle_started_at": cycle_started_at,
        "escalated_at": escalated_at,
        "first_response_at": first_response_at,
        "closed_at": ticket["closed_at"],
        "policy": json.dumps(policy),
        "schedule": json.dumps(schedule),
        "last_status_event_at": ticket["last_status_event_at"],
    })
    if inserted is not None and timing["frt_deadline"] is not None and timing["ttr_deadline"] is not None:
        await recalculate_ticket_metrics(connection, **identifiers, calculated_at=calculated_at)


async def reconcile_ticket_state(
    connection: AsyncConnection,
    candidate: ReconciliationCandidate,
    *,
    company_id: UUID,
    calculated_at: datetime,
) -> None:
    """Rebuild missing or stale SLA state from the authoritative current cycle."""
    raise NotImplementedError
