from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine


def create_db_engine(dsn: str) -> AsyncEngine:
    try:
        url = make_url(dsn)
    except ArgumentError:
        raise ValueError("SLA_DB_DSN must be a PostgreSQL URL") from None
    if url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError("SLA_DB_DSN must use PostgreSQL with psycopg")

    return create_async_engine(url.set(drivername="postgresql+psycopg"), pool_pre_ping=True)


@asynccontextmanager
async def analytics_transaction(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    async with engine.begin() as connection:
        # LOCAL restores the login role when the transaction ends.
        await connection.execute(text("SET LOCAL ROLE analytics_svc"))
        yield connection


@asynccontextmanager
async def company_transaction(
    engine: AsyncEngine, company_id: UUID
) -> AsyncIterator[AsyncConnection]:
    """Apply the company context only for the lifetime of the transaction."""
    if company_id.int == 0:
        raise ValueError("company_id must not be empty")

    async with analytics_transaction(engine) as connection:
        await connection.execute(
            text("SELECT set_config('app.current_company_id', :company_id, true)"),
            {"company_id": str(company_id)},
        )
        yield connection
