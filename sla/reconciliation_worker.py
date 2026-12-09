import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from background_workers import SHUTDOWN_TIMEOUT
from deadline_scheduler import run_periodic_sweep
from ticket_recovery import reconcile_company_ticket_state

logger = logging.getLogger(__name__)
RECONCILIATION_PAGE_SIZE = 50


async def list_reconciliation_companies(engine: AsyncEngine) -> list[UUID]:
    """Find company IDs with tickets in the source database."""
    async with engine.begin() as connection:
        await connection.execute(text("SET TRANSACTION READ ONLY"))
        await connection.execute(text("SET LOCAL ROLE analytics_background_svc"))
        companies = await connection.scalars(text("""
            SELECT DISTINCT company_id FROM public.tickets ORDER BY company_id
        """))
        return list(companies)


@asynccontextmanager
async def running_reconciliation(
    engine: AsyncEngine, *, interval_seconds: float = 600,
) -> AsyncIterator[None]:
    """Run reconciliation at startup and periodically until shutdown."""
    stop = asyncio.Event()

    async def sweep(through: datetime) -> None:
        for company_id in await list_reconciliation_companies(engine):
            if stop.is_set():
                break
            try:
                await reconcile_company_ticket_state(
                    engine, company_id=company_id, through=through, page_size=RECONCILIATION_PAGE_SIZE,
                )
            except Exception:
                logger.exception("SLA reconciliation failed for company %s", company_id)

    async with asyncio.TaskGroup() as tasks:
        worker = tasks.create_task(run_periodic_sweep(sweep, stop, interval_seconds=interval_seconds))
        try:
            yield
        finally:
            stop.set()
            _, pending = await asyncio.wait({worker}, timeout=SHUTDOWN_TIMEOUT)
            if pending:
                worker.cancel()
