from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def read_current_ticket_sources(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    ticket_ids: Collection[UUID],
    calculated_at: datetime,
) -> dict[UUID, dict[str, Any]]:
    """Read current ticket cycles and their frozen SLA inputs from the main API database."""
    if not ticket_ids:
        return {}

    result = await connection.execute(text("""
        SELECT ticket.id AS ticket_id, ticket.status, ticket.escalation_level, ticket.assigned_operator_id,
               ticket.updated_at AS source_updated_at,
               cycle.started_at AS cycle_started_at, cycle.escalated_at, cycle.closed_at,
               CASE WHEN cycle.first_response_at >= (
                   CASE WHEN ticket.escalation_level = 'l2'
                        THEN COALESCE(cycle.escalated_at, cycle.started_at)
                        ELSE cycle.started_at END
               ) THEN cycle.first_response_at END AS first_response_at,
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
        WHERE ticket.company_id = :company_id AND ticket.id = ANY(CAST(:ticket_ids AS uuid[]))
          AND ticket.updated_at <= :calculated_at
    """), {"company_id": company_id, "ticket_ids": list(ticket_ids), "calculated_at": calculated_at})

    sources = {}
    for row in result.mappings():
        source = dict(row)
        days = source.pop("schedule_days")
        source["schedule"] = {
            "timezone": days[0]["timezone"] if days else "Europe/Moscow",
            "days": [{key: value for key, value in day.items() if key != "timezone"} for day in days],
        }
        sources[source["ticket_id"]] = source
    return sources
