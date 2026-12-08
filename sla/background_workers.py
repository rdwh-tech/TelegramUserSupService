from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from aio_pika.abc import AbstractConnection
from sqlalchemy.ext.asyncio import AsyncEngine


async def list_companies_with_background_work(engine: AsyncEngine) -> list[UUID]:
    """Find company IDs that have due tickets or notifications."""
    raise NotImplementedError


@asynccontextmanager
async def running_sla_workers(
    engine: AsyncEngine, broker: AbstractConnection,
) -> AsyncIterator[None]:
    raise NotImplementedError
    yield
