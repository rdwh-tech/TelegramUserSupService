import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from functools import partial
from uuid import UUID

from aio_pika.abc import AbstractConnection
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from deadline_processing import process_ticket_deadline
from deadline_scheduler import process_due_batch, run_deadline_scheduler
from event_publisher import running_sla_outbox

logger = logging.getLogger(__name__)
DEADLINE_BATCH_SIZE = 50
SHUTDOWN_TIMEOUT = 10


async def list_companies_with_background_work(engine: AsyncEngine) -> list[UUID]:
    """Find company IDs across tenants without reading ticket or notification contents."""
    async with engine.begin() as connection:
        await connection.execute(text("SET TRANSACTION READ ONLY"))
        await connection.execute(text("SET LOCAL ROLE analytics_background_svc"))
        companies = await connection.scalars(text("""
            SELECT company_id
            FROM analytics.ticket_state
            WHERE next_check_at <= CURRENT_TIMESTAMP
            UNION
            SELECT company_id
            FROM analytics.sla_outbox
            WHERE published_at IS NULL AND available_at <= CURRENT_TIMESTAMP
            ORDER BY company_id
        """))
        return list(companies)


@asynccontextmanager
async def running_sla_workers(
    engine: AsyncEngine, broker: AbstractConnection,
) -> AsyncIterator[None]:
    """Start both workers and stop them before closing their connections."""
    stop = asyncio.Event()

    async def list_companies() -> list[UUID]:
        try:
            return await list_companies_with_background_work(engine)
        except SQLAlchemyError:
            logger.exception("Could not find companies with pending SLA work")
            return []

    async def run_sweep(now: datetime) -> None:
        for company_id in await list_companies():
            if stop.is_set():
                break
            try:
                await process_due_batch(
                    engine, company_id=company_id, now=now, limit=DEADLINE_BATCH_SIZE,
                    process_ticket=partial(process_ticket_deadline, company_id=company_id),
                )
            except Exception:
                logger.exception("SLA deadline batch failed for company %s", company_id)

    async with running_sla_outbox(engine, broker, list_companies), asyncio.TaskGroup() as tasks:
        scheduler = tasks.create_task(run_deadline_scheduler(run_sweep, stop))
        try:
            yield
        finally:
            stop.set()
            _, pending = await asyncio.wait({scheduler}, timeout=SHUTDOWN_TIMEOUT)
            if pending:
                scheduler.cancel()
