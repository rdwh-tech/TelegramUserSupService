from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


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
    raise NotImplementedError


async def close_client_waits(connection: AsyncConnection, message: MessageForSLA) -> int:
    raise NotImplementedError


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
