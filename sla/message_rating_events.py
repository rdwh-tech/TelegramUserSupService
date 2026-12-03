from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from message_processing import MessageForSLA
from rating_processing import TicketRating


@dataclass(frozen=True)
class MessageCreated:
    message_id: UUID
    data: MessageForSLA


type MessageOrRating = MessageCreated | TicketRating


class MessageTicketNotReady(LookupError):
    """A message arrived before the current company has state for its ticket."""


def decode_message_rating_event(
    event_type: str, *, company_id: UUID, payload: dict[str, object]
) -> MessageOrRating | None:
    raise NotImplementedError


async def apply_message_rating_event(connection: AsyncConnection, operation: MessageOrRating) -> bool:
    raise NotImplementedError
