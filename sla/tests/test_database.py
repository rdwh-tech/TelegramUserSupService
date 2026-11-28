import asyncio
import os
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url

from database import analytics_transaction, company_transaction, create_db_engine
from main import Settings, create_app


@pytest.fixture
def database_dsn() -> str:
    dsn = os.environ.get("SLA_TEST_DB_DSN")
    if not dsn:
        pytest.skip("SLA_TEST_DB_DSN must point to a PostgreSQL test login")
    return dsn


def test_database_role_is_local_to_transaction(database_dsn: str) -> None:
    async def check_role() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with analytics_transaction(engine) as connection:
                result = await connection.execute(
                    text("SELECT current_user, session_user, pg_backend_pid()")
                )
                role, login, backend_pid = result.one()
                assert role == "analytics_svc"
                assert role != login

            async with engine.connect() as connection:
                result = await connection.execute(
                    text("SELECT current_user, pg_backend_pid()")
                )
                assert result.one() == (login, backend_pid)
        finally:
            await engine.dispose()

    asyncio.run(check_role())


def test_readiness_can_query_database_using_analytics_role(database_dsn: str) -> None:
    settings = Settings(db_dsn=SecretStr(database_dsn))

    with TestClient(create_app(settings)) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_database_login_failure_does_not_fail_health(database_dsn: str) -> None:
    invalid_url = make_url(database_dsn).set(password="invalid-sla-test-password")
    settings = Settings(
        db_dsn=SecretStr(invalid_url.render_as_string(hide_password=False))
    )

    with TestClient(create_app(settings)) as client:
        readiness = client.get("/ready")
        health = client.get("/health")

    assert readiness.status_code == 503
    assert readiness.json() == {"status": "not_ready"}
    assert health.status_code == 200


def test_company_context_is_isolated_on_reused_connection(database_dsn: str) -> None:
    first_company = UUID("00000000-0000-0000-0000-000000000001")
    second_company = UUID("00000000-0000-0000-0000-000000000002")
    select_companies = text("SELECT company_id FROM sla_test.schedules")
    select_backend_pid = text("SELECT pg_backend_pid()")

    async def check_isolation() -> None:
        engine = create_db_engine(database_dsn)
        try:
            async with company_transaction(engine, first_company) as connection:
                original_pid = await connection.scalar(select_backend_pid)
                assert (await connection.scalars(select_companies)).all() == [first_company]

            async with analytics_transaction(engine) as connection:
                assert await connection.scalar(select_backend_pid) == original_pid
                assert (await connection.scalars(select_companies)).all() == []

            with pytest.raises(RuntimeError, match="cancel this transaction"):
                async with company_transaction(engine, second_company) as connection:
                    assert await connection.scalar(select_backend_pid) == original_pid
                    assert (await connection.scalars(select_companies)).all() == [second_company]
                    raise RuntimeError("cancel this transaction")

            async with analytics_transaction(engine) as connection:
                assert await connection.scalar(select_backend_pid) == original_pid
                assert (await connection.scalars(select_companies)).all() == []
        finally:
            await engine.dispose()

    asyncio.run(check_isolation())


def test_company_context_rejects_an_empty_company_id(database_dsn: str) -> None:
    async def check_validation() -> None:
        engine = create_db_engine(database_dsn)
        try:
            with pytest.raises(ValueError, match="company_id"):
                async with company_transaction(engine, UUID(int=0)):
                    pytest.fail("an empty company ID must be rejected before querying")
        finally:
            await engine.dispose()

    asyncio.run(check_validation())
