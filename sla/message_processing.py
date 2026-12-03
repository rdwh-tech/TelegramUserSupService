from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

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


async def record_first_response(connection: AsyncConnection, message: MessageForSLA) -> bool:
    raise NotImplementedError
