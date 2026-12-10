from asyncio import Task
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from aio_pika.abc import AbstractConnection
from sqlalchemy.ext.asyncio import AsyncEngine


@asynccontextmanager
async def running_event_consumer(
    engine: AsyncEngine,
    broker: AbstractConnection,
    *,
    prefetch_count: int,
    shutdown_timeout: float = 10.0,
) -> AsyncIterator[Task[None]]:
    """Run the analytics consumer for the lifetime of the app."""
    raise NotImplementedError
    yield
