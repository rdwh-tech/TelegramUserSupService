import asyncio
from datetime import datetime
from uuid import UUID

import pytest
import test_database
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_analytics_app import HEADERS, PREFIX, authenticated_app

from database import company_transaction, create_db_engine

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

COMPANY = UUID(int=6400)
ACTIVE_TICKET = UUID(int=6401)
CLOSED_TICKET = UUID(int=6402)
FOREIGN_TICKET = UUID(int=6501)
UNKNOWN_TICKET = UUID(int=6599)


def test_fresh_escalated_ticket_uses_its_current_cycle_without_writing_analytics_state(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = authenticated_app(monkeypatch, migrated_database_dsn, company_id=COMPANY, role="operator_l2")
    with TestClient(app) as client:
        response = client.get(PREFIX + f"/tickets/{ACTIVE_TICKET}/sla", headers=HEADERS)

    assert response.status_code == 200
    status = response.json()
    assert status["escalation_level"] == "l2"
    assert status["frt"]["limit_minutes"] == 5
    assert status["frt"]["actual_minutes"] is None
    assert datetime.fromisoformat(status["frt"]["deadline_at"]) == datetime.fromisoformat("2026-12-08T09:10:00Z")
    assert status["ttr"]["limit_minutes"] == 30
    assert datetime.fromisoformat(status["ttr"]["deadline_at"]) == datetime.fromisoformat("2026-12-08T09:30:00Z")

    async def verify_no_writes() -> None:
        engine = create_db_engine(migrated_database_dsn)
        try:
            async with company_transaction(engine, COMPANY) as connection:
                exists = await connection.execute(text("""
                    SELECT EXISTS(SELECT 1 FROM analytics.ticket_state WHERE ticket_id = :ticket_id),
                           EXISTS(SELECT 1 FROM public.ticket_sla_metrics WHERE ticket_id = :ticket_id)
                """), {"ticket_id": ACTIVE_TICKET})
                assert exists.one() == (False, False)
        finally:
            await engine.dispose()

    asyncio.run(verify_no_writes())


def test_fresh_closed_ticket_uses_the_company_schedule_when_the_snapshot_is_empty(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = authenticated_app(monkeypatch, migrated_database_dsn, company_id=COMPANY)
    with TestClient(app) as client:
        response = client.get(PREFIX + f"/tickets/{CLOSED_TICKET}/sla", headers=HEADERS)

    assert response.status_code == 200
    status = response.json()
    assert status["sla_status"] == "ok"
    assert status["is_paused"] is False
    assert status["frt"]["actual_minutes"] == 4
    assert status["ttr"]["actual_minutes"] == 39
    assert status["ttr"]["remaining_working_minutes"] is None


def test_batch_calculates_only_visible_fresh_tickets_and_preserves_input_order(
    migrated_database_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = authenticated_app(monkeypatch, migrated_database_dsn, company_id=COMPANY, role="operator_l2")
    with TestClient(app) as client:
        response = client.post(PREFIX + "/tickets/sla-batch", headers=HEADERS, json={
            "ticket_ids": [str(ticket_id) for ticket_id in [
                CLOSED_TICKET, FOREIGN_TICKET, ACTIVE_TICKET, UNKNOWN_TICKET, CLOSED_TICKET,
            ]],
        })
        foreign = client.get(PREFIX + f"/tickets/{FOREIGN_TICKET}/sla", headers=HEADERS)
        unknown = client.get(PREFIX + f"/tickets/{UNKNOWN_TICKET}/sla", headers=HEADERS)

    assert response.status_code == 200
    batch = response.json()
    assert [item["ticket_id"] for item in batch["items"]] == [
        str(CLOSED_TICKET), str(ACTIVE_TICKET), str(CLOSED_TICKET),
    ]
    assert len({item["calculated_at"] for item in batch["items"]}) == 1
    assert batch["not_found"] == [str(FOREIGN_TICKET), str(UNKNOWN_TICKET)]
    for missing in (foreign, unknown):
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "TICKET_NOT_FOUND"
