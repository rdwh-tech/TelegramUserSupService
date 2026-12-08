import json
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from art_recovery import restore_response_waits
from metrics_persistence import recalculate_ticket_metrics
from reconciliation import ReconciliationCandidate, reconcile_company
from ticket_state import EscalationLevel, TicketStatus, calculate_ticket_timing


async def restore_missing_ticket_state(
    connection: AsyncConnection,
    candidate: ReconciliationCandidate,
    *,
    company_id: UUID,
    calculated_at: datetime,
) -> None:
    """Restore a missing SLA state from the authoritative current cycle."""
    await _recover_ticket_state(
        connection, candidate, company_id=company_id, calculated_at=calculated_at, refresh_existing=False,
    )


async def reconcile_ticket_state(
    connection: AsyncConnection,
    candidate: ReconciliationCandidate,
    *,
    company_id: UUID,
    calculated_at: datetime,
) -> None:
    """Rebuild missing or stale SLA state from the authoritative current cycle."""
    await _recover_ticket_state(
        connection, candidate, company_id=company_id, calculated_at=calculated_at, refresh_existing=True,
    )


async def reconcile_company_ticket_state(
    engine: AsyncEngine, *, company_id: UUID, through: datetime, page_size: int,
) -> int:
    """Rebuild ticket states and ART waits in the same checkpointed pass."""

    async def restore(connection: AsyncConnection, candidate: ReconciliationCandidate) -> None:
        await reconcile_ticket_state(
            connection, candidate, company_id=company_id, calculated_at=through,
        )
        await restore_response_waits(
            connection, company_id=company_id, ticket_id=candidate.ticket_id, through=through,
        )

    return await reconcile_company(
        engine, company_id=company_id, through=through, page_size=page_size, restore_ticket=restore,
    )


async def _recover_ticket_state(
    connection: AsyncConnection,
    candidate: ReconciliationCandidate,
    *,
    company_id: UUID,
    calculated_at: datetime,
    refresh_existing: bool,
) -> None:
    identifiers = {"company_id": company_id, "ticket_id": candidate.ticket_id}
    current = await connection.execute(text("""
        SELECT status, escalation_level, assigned_operator_id, cycle_started_at, escalated_at,
               first_response_at, closed_at, policy, schedule, last_status_event_at
        FROM analytics.ticket_state
        WHERE ticket_id = :ticket_id AND company_id = :company_id
        FOR UPDATE
    """), identifiers)
    existing = current.mappings().one_or_none()
    if existing is not None and not refresh_existing:
        return

    result = await connection.execute(text("""
        SELECT ticket.status, ticket.escalation_level, ticket.assigned_operator_id,
               ticket.updated_at AS source_updated_at,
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
          AND ticket.updated_at <= :calculated_at
    """), {**identifiers, "calculated_at": calculated_at})
    ticket = result.mappings().one_or_none()
    if ticket is None:
        return

    cycle_started_at = ticket["started_at"]
    same_cycle = existing is not None and existing["cycle_started_at"] == cycle_started_at
    if existing is not None:
        if existing["cycle_started_at"] > cycle_started_at:
            return
        if same_cycle and any(
            existing[field] is not None and existing[field] > ticket["source_updated_at"]
            for field in ("last_status_event_at", "escalated_at", "first_response_at", "closed_at")
        ):
            return

    days = ticket["schedule_days"]
    schedule = {
        "timezone": days[0]["timezone"] if days else "Europe/Moscow",
        "days": [{field: value for field, value in day.items() if field != "timezone"} for day in days],
    }
    policy = ticket["policy"]
    last_status_event_at = ticket["last_status_event_at"]
    if same_cycle:
        schedule, policy = existing["schedule"], existing["policy"]
        last_status_event_at = max(last_status_event_at, existing["last_status_event_at"])

    level = EscalationLevel(ticket["escalation_level"])
    limits = policy[level]
    timer_limits = (limits["frt_limit_minutes"], limits["ttr_limit_minutes"])
    if any(not isinstance(limit, int) or limit <= 0 for limit in timer_limits):
        raise ValueError(f"Ticket {candidate.ticket_id} has invalid SLA timer limits")

    escalated_at = ticket["escalated_at"]
    frt_started_at = cycle_started_at
    if level is EscalationLevel.L2 and escalated_at is not None:
        frt_started_at = escalated_at
    first_responses = [ticket["first_response_at"]]
    if same_cycle and existing["escalation_level"] == level:
        first_responses.append(existing["first_response_at"])
    first_response_at = min(
        (response for response in first_responses if response is not None and response >= frt_started_at),
        default=None,
    )
    fields = {
        "status": ticket["status"],
        "escalation_level": level.value,
        "assigned_operator_id": ticket["assigned_operator_id"],
        "cycle_started_at": cycle_started_at,
        "escalated_at": escalated_at,
        "first_response_at": first_response_at,
        "closed_at": ticket["closed_at"],
        "policy": policy,
        "schedule": schedule,
        "last_status_event_at": last_status_event_at,
    }
    if existing is not None and all(existing[name] == value for name, value in fields.items()):
        return

    timing = calculate_ticket_timing(
        schedule, limits, frt_started_at=frt_started_at, ttr_started_at=cycle_started_at,
        as_of=calculated_at, first_response_at=first_response_at,
    )
    if ticket["status"] == TicketStatus.CLOSED:
        timing["next_check_at"] = None

    written = await connection.scalar(text("""
        INSERT INTO analytics.ticket_state (
            ticket_id, company_id, status, escalation_level, assigned_operator_id,
            cycle_started_at, escalated_at, first_response_at, closed_at, policy,
            schedule, last_status_event_at, frt_deadline, ttr_deadline, next_check_at
        ) VALUES (
            :ticket_id, :company_id, :status, :escalation_level, :assigned_operator_id,
            :cycle_started_at, :escalated_at, :first_response_at, :closed_at, CAST(:policy AS jsonb),
            CAST(:schedule AS jsonb), :last_status_event_at, :frt_deadline, :ttr_deadline, :next_check_at
        )
        ON CONFLICT (ticket_id) DO UPDATE SET
            status = EXCLUDED.status,
            escalation_level = EXCLUDED.escalation_level,
            assigned_operator_id = EXCLUDED.assigned_operator_id,
            cycle_started_at = EXCLUDED.cycle_started_at,
            escalated_at = EXCLUDED.escalated_at,
            first_response_at = EXCLUDED.first_response_at,
            closed_at = EXCLUDED.closed_at,
            policy = EXCLUDED.policy,
            schedule = EXCLUDED.schedule,
            last_status_event_at = EXCLUDED.last_status_event_at,
            frt_deadline = EXCLUDED.frt_deadline,
            ttr_deadline = EXCLUDED.ttr_deadline,
            next_check_at = EXCLUDED.next_check_at,
            frt_breach_notified = :same_cycle AND ticket_state.frt_breach_notified,
            ttr_breach_notified = :same_cycle AND ticket_state.ttr_breach_notified,
            updated_at = CURRENT_TIMESTAMP
        WHERE :update_locked_state
        RETURNING ticket_id
    """), {
        **identifiers,
        **timing,
        **fields,
        "policy": json.dumps(policy),
        "schedule": json.dumps(schedule),
        "same_cycle": same_cycle,
        "update_locked_state": existing is not None,
    })
    if written is None:
        if refresh_existing:
            # A consumer inserted the missing row after our lock query. Retry the sweep.
            raise RuntimeError(f"SLA state appeared during reconciliation for ticket {candidate.ticket_id}")
        return
    if timing["frt_deadline"] is not None and timing["ttr_deadline"] is not None:
        await recalculate_ticket_metrics(connection, **identifiers, calculated_at=calculated_at)
