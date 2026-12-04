from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from sla_math import SLAResult


async def recalculate_ticket_metrics(
    connection: AsyncConnection,
    *,
    company_id: UUID,
    ticket_id: UUID,
    calculated_at: datetime,
) -> SLAResult | None:
    raise NotImplementedError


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
