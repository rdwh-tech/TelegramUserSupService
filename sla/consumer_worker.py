import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from aio_pika.abc import AbstractConnection
from sqlalchemy.ext.asyncio import AsyncEngine

from broker import ANALYTICS_QUEUE
from event_consumer import consume_events
from event_dispatch import decode_sla_event

logger = logging.getLogger(__name__)


@asynccontextmanager
async def running_event_consumer(
    engine: AsyncEngine,
    broker: AbstractConnection,
    *,
    prefetch_count: int,
    shutdown_timeout: float = 10.0,
) -> AsyncIterator[asyncio.Task[None]]:
    """Stop receiving deliveries before closing the app's connections."""
    async def consume() -> None:
        try:
            await consume_events(broker, ANALYTICS_QUEUE, engine, decode_sla_event, prefetch_count=prefetch_count)
        except Exception:
            logger.exception("SLA event consumer stopped unexpectedly")
        else:
            logger.warning("SLA event consumer exited")

    worker = asyncio.create_task(consume(), name="sla-event-consumer")
    try:
        yield worker
    finally:
        worker.cancel()
        _, pending = await asyncio.wait({worker}, timeout=shutdown_timeout)
        if pending:
            logger.warning("Cancelling SLA delivery after the consumer shutdown timeout")
            # The first cancellation lets consume_deliveries finish the shielded
            # handler. The second cancels that handler if it still has not finished.
            worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
