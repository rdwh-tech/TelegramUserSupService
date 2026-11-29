import asyncio
import os

from alembic import context
from sqlalchemy.engine import Connection

from database import analytics_transaction, create_db_engine


def run_revisions(connection: Connection) -> None:
    context.configure(connection=connection, version_table_schema="analytics")
    with context.begin_transaction():
        context.run_migrations()


async def migrate() -> None:
    dsn = os.environ.get("SLA_DB_DSN")
    if not dsn:
        raise RuntimeError("SLA_DB_DSN is required to run SLA migrations")

    engine = create_db_engine(dsn)
    try:
        async with analytics_transaction(engine) as connection:
            await connection.run_sync(run_revisions)
    finally:
        await engine.dispose()


asyncio.run(migrate())
