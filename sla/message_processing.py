from dataclasses import dataclass
from datetime import datetime, time
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection

from working_hours import WorkingSchedule, working_minutes


type MessageSender = Literal["client", "operator", "system"]
type MessageLine = Literal["l1", "l2"]


@dataclass(frozen=True)
class MessageForSLA:
    company_id: UUID
    ticket_id: UUID
    sender_type: MessageSender
    has_text: bool
    escalation_level: MessageLine
    created_at: datetime


async def open_client_wait(
    connection: AsyncConnection, message: MessageForSLA, *, message_id: UUID
) -> bool:
    """Track a customer message sent after the first response in the current cycle."""
    if message.sender_type != "client":
        return False
    ticket = await _lock_ticket_for_art(connection, message)
    if ticket is None or ticket["first_response_at"] is None:
        return False
    if message.created_at <= ticket["first_response_at"]:
        return False

    inserted = await connection.scalar(text("""
        INSERT INTO analytics.response_times (
            company_id, ticket_id, client_message_id, client_message_at
        )
        SELECT :company_id, :ticket_id, :message_id, :created_at
        WHERE NOT EXISTS (
            SELECT 1 FROM analytics.response_times
            WHERE company_id = :company_id AND ticket_id = :ticket_id
              AND client_message_id = :message_id
        )
        RETURNING id
    """), {
        "company_id": message.company_id,
        "ticket_id": message.ticket_id,
        "message_id": message_id,
        "created_at": message.created_at,
    })
    return inserted is not None


async def close_client_waits(connection: AsyncConnection, message: MessageForSLA) -> int:
    """Use the nearest known operator reply after each wait in the current cycle."""
    if message.sender_type != "operator":
        return 0
    ticket = await _lock_ticket_for_art(connection, message)
    if ticket is None:
        return 0

    result = await connection.execute(text("""
        SELECT id, client_message_at
        FROM analytics.response_times
        WHERE company_id = :company_id AND ticket_id = :ticket_id
          AND client_message_at >= :cycle_started_at AND client_message_at < :reply_at
          AND (answered_at IS NULL OR :reply_at < answered_at)
    """), {
        "company_id": message.company_id,
        "ticket_id": message.ticket_id,
        "cycle_started_at": ticket["cycle_started_at"],
        "reply_at": message.created_at,
    })
    waits = result.mappings().all()
    if not waits:
        return 0

    snapshot = ticket["schedule"]
    schedule = WorkingSchedule(
        timezone=snapshot["timezone"],
        shifts={
            day["day_of_week"]: (time.fromisoformat(day["start_time"]), time.fromisoformat(day["end_time"]))
            for day in snapshot["days"]
            if day["is_working_day"]
        },
    )
    await connection.execute(text("""
        UPDATE analytics.response_times
        SET answered_at = :reply_at, wait_minutes = :wait_minutes
        WHERE id = :id AND company_id = :company_id AND ticket_id = :ticket_id
    """), [
        {
            "id": wait["id"],
            "company_id": message.company_id,
            "ticket_id": message.ticket_id,
            "reply_at": message.created_at,
            "wait_minutes": working_minutes(schedule, wait["client_message_at"], message.created_at),
        }
        for wait in waits
    ])
    return len(waits)


async def _lock_ticket_for_art(
    connection: AsyncConnection, message: MessageForSLA,
) -> RowMapping | None:
    # Serialize writes to waits for a ticket so repeated deliveries cannot create duplicate rows.
    result = await connection.execute(text("""
        SELECT cycle_started_at, first_response_at, schedule
        FROM analytics.ticket_state
        WHERE company_id = :company_id AND ticket_id = :ticket_id
          AND :created_at >= cycle_started_at
          AND (closed_at IS NULL OR :created_at <= closed_at)
        FOR UPDATE
    """), {
        "company_id": message.company_id,
        "ticket_id": message.ticket_id,
        "created_at": message.created_at,
    })
    return result.mappings().one_or_none()


async def record_first_response(connection: AsyncConnection, message: MessageForSLA) -> bool:
    """Keep the earliest text response in the ticket's current cycle and line."""
    if message.sender_type != "operator" or not message.has_text:
        return False

    updated = await connection.scalar(text("""
        UPDATE analytics.ticket_state
        SET first_response_at = :created_at, updated_at = CURRENT_TIMESTAMP
        WHERE ticket_id = :ticket_id AND company_id = :company_id
          AND escalation_level = :line
          AND :created_at >= cycle_started_at
          AND (:line = 'l1' OR escalated_at IS NULL OR :created_at >= escalated_at)
          AND (closed_at IS NULL OR :created_at <= closed_at)
          AND (first_response_at IS NULL OR :created_at < first_response_at)
        RETURNING ticket_id
    """), {
        "ticket_id": message.ticket_id,
        "company_id": message.company_id,
        "line": message.escalation_level,
        "created_at": message.created_at,
    })
    return updated is not None
