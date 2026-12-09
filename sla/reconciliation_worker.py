from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncEngine


async def list_reconciliation_companies(engine: AsyncEngine) -> list[UUID]:
    """Find company IDs with tickets in the source database."""
    raise NotImplementedError


@asynccontextmanager
async def running_reconciliation(
    engine: AsyncEngine, *, interval_seconds: float = 600,
) -> AsyncIterator[None]:
    """Run reconciliation at startup and periodically until shutdown."""
    raise NotImplementedError
    yield
