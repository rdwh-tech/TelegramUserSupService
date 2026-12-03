from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


async def process_event_once(
    engine: AsyncEngine,
    event_id: UUID,
    company_id: UUID,
    apply_event: Callable[[AsyncConnection], Awaitable[None]],
) -> bool:
    raise NotImplementedError
