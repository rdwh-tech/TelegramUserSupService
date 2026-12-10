from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from working_hours import schedule_from_snapshot, working_minutes


async def restore_response_waits(
    connection: AsyncConnection, *, company_id: UUID, ticket_id: UUID, through: datetime,
) -> int:
    """Recover ART waits for the current cycle using only message metadata."""
    identifiers = {"company_id": company_id, "ticket_id": ticket_id}
    result = await connection.execute(text("""
        SELECT cycle_started_at, first_response_at, closed_at, schedule
        FROM analytics.ticket_state
        WHERE company_id = :company_id AND ticket_id = :ticket_id
        FOR UPDATE
    """), identifiers)
    ticket = result.mappings().one_or_none()
    if ticket is None or ticket["first_response_at"] is None:
        return 0

    closed_at = ticket["closed_at"]
    end = min(through, closed_at) if closed_at is not None else through
    # GROUPS skips every message with the same timestamp as the client's message.
    result = await connection.execute(text("""
        WITH dialog AS (
            SELECT id, sender_type, created_at,
                   min(created_at) FILTER (WHERE sender_type = 'operator') OVER (
                       ORDER BY created_at GROUPS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING
                   ) AS answered_at
            FROM public.ticket_messages
            WHERE ticket_id = :ticket_id AND created_at >= :cycle_started_at
              AND created_at > :first_response_at AND created_at <= :end
        )
        SELECT dialog.id AS client_message_id, dialog.created_at AS client_message_at,
               dialog.answered_at, stored.id AS wait_id
        FROM dialog
        LEFT JOIN analytics.response_times AS stored
          ON stored.company_id = :company_id AND stored.ticket_id = :ticket_id
         AND stored.client_message_id = dialog.id
        WHERE dialog.sender_type = 'client'
          AND (stored.id IS NULL OR (
              dialog.answered_at IS NOT NULL
              AND (stored.answered_at IS NULL OR dialog.answered_at < stored.answered_at)
          ))
    """), {
        **identifiers,
        "cycle_started_at": ticket["cycle_started_at"],
        "first_response_at": ticket["first_response_at"],
        "end": end,
    })
    waits = result.mappings().all()
    if not waits:
        return 0

    schedule = schedule_from_snapshot(ticket["schedule"])
    inserts = []
    updates = []
    for wait in waits:
        answered_at = wait["answered_at"]
        sent_at = wait["client_message_at"]
        row = {
            **identifiers,
            **wait,
            "wait_minutes": working_minutes(schedule, sent_at, answered_at) if answered_at else None,
        }
        if wait["wait_id"] is None:
            inserts.append(row)
        else:
            updates.append(row)

    if inserts:
        await connection.execute(text("""
            INSERT INTO analytics.response_times (
                company_id, ticket_id, client_message_id, client_message_at, answered_at, wait_minutes
            ) VALUES (
                :company_id, :ticket_id, :client_message_id, :client_message_at, :answered_at, :wait_minutes
            )
        """), inserts)
    if updates:
        await connection.execute(text("""
            UPDATE analytics.response_times
            SET answered_at = :answered_at, wait_minutes = :wait_minutes
            WHERE id = :wait_id AND company_id = :company_id AND ticket_id = :ticket_id
        """), updates)
    return len(waits)
