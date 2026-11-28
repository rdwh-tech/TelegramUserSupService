from contextlib import AbstractAsyncContextManager

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


def create_db_engine(dsn: str) -> AsyncEngine:
    raise NotImplementedError


def analytics_transaction(engine: AsyncEngine) -> AbstractAsyncContextManager[AsyncConnection]:
    raise NotImplementedError
