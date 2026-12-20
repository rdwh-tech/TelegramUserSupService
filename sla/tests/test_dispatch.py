import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import test_database
from fastapi.testclient import TestClient
from test_operator_routes import app_with_test_session, PERIOD

from database import create_db_engine
from dispatch_routes import router
from event_consumer import InvalidIncomingEvent
from event_dispatch import decode_sla_event
from event_processing import process_event_once

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn
PATH = "/analytics/v1/dispatch"


@pytest.mark.parametrize("role,status,params", [
    (None, 401, {}), ("operator_l2", 403, {}), ("admin", 503, {}),
    ("admin", 422, {"level": "admin"}), ("admin", 422, {"operator_id": "bad"}),
    ("admin", 422, {"from": PERIOD["to"]}),
    ("admin", 422, {"from": "2026-01-01T00:00:00Z"}),
    ("admin", 422, {"to": "2026-12-08T11:00:00"}),
])
def test_dispatch_access(role, status, params):
    app = app_with_test_session(role=role)
    app.include_router(router)
    with TestClient(app) as c:
        assert c.get(PATH, params=PERIOD | params).status_code == status


def test_dispatch_facts(migrated_database_dsn):
    start = datetime(2026, 12, 8, 9, tzinfo=UTC)
    tenant, first, second = uuid4(), uuid4(), uuid4()

    async def seed():
        engine = create_db_engine(migrated_database_dsn)

        async def send(payload, company=tenant):
            event = decode_sla_event({
                "company_id": str(company), "event_type": "dispatch.offer_resolved",
                "event_id": str(uuid4()), "correlation_id": str(uuid4()),
                "occurred_at": datetime.now(UTC).isoformat(), "schema_version": 1, "payload": payload,
            })
            await process_event_once(engine, event.event_id, company, event.apply)

        try:
            for outcome, reason, duration, queue in [
                ("accepted", "accept", 20, 90), ("expired", "timeout", 45, 50),
                ("cancelled", "mode_change", 2, 3), ("skipped", "skip", 2, 3),
                ("accepted", "accept", 10, 30),
            ]:
                at = start + timedelta(seconds=queue)
                payload = {
                    "offer_id": str(uuid4()), "ticket_id": str(uuid4()), "cycle_number": 1,
                    "operator_id": str(second if duration == 20 else first),
                    "level": "l2" if duration == 20 else "l1",
                    "outcome": outcome, "reason": reason, "queued_at": start.isoformat(),
                    "offered_at": (at - timedelta(seconds=duration)).isoformat(),
                    "resolved_at": at.isoformat(),
                }
                await send(payload)
                await send(payload)
                await send(payload, uuid4())
            for change in [{"reason": "timeout"}, {"cycle_number": 0}, {"level": "l3"},
                           {"resolved_at": start.isoformat()}, {"ticket_id": str(uuid4())}]:
                with pytest.raises(InvalidIncomingEvent):
                    await send(payload | change)
        finally:
            await engine.dispose()

    asyncio.run(seed())
    app = app_with_test_session(dsn=migrated_database_dsn, company=tenant)
    app.include_router(router)
    with TestClient(app) as client:
        def read(**args):
            response = client.get(PATH, params=PERIOD | args)
            assert response.status_code == 200, response.text
            return response.json()

        assert read()["total"] == {
            "accepted": 2, "expired": 1, "skipped": 1, "cancelled": 1,
            "acceptance_rate": 0.5, "median_accept_seconds": 15, "median_queue_seconds": 60,
        }
        assert read(level="l2")["rows"][0]["operator_id"] == str(second)
        assert read(operator_id=str(first))["total"]["acceptance_rate"] == pytest.approx(1/3)
        empty = read(to="2026-12-08T09:00:03Z")
        assert empty["rows"] == [] and empty["total"]["accepted"] == 0
        assert empty["total"]["acceptance_rate"] is None
        assert empty["total"]["median_queue_seconds"] is None
