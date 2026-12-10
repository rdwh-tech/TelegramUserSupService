from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from uuid import UUID

import pytest
import test_database
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from test_deadline_processing import COMPANY, START, seed_ticket
from test_ticket_sla_queries import FOREIGN_TICKET, MISSING_TICKET, OTHER_COMPANY

from database import company_transaction, create_db_engine
from ticket_sla_routes import router

database_dsn = test_database.database_dsn
migrated_database_dsn = test_database.migrated_database_dsn

PREFIX = "/analytics/v1/tickets"
BATCH = f"{PREFIX}/sla-batch"
FIRST_TICKET = UUID(int=3101)
SECOND_TICKET = UUID(int=3102)
REQUEST_ID = UUID(int=19)


def app_with_test_session(
    *, role: str | None = "admin", dsn: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        engine = create_db_engine(dsn) if dsn else None
        try:
            if engine is not None:
                async with company_transaction(engine, COMPANY) as connection:
                    await seed_ticket(connection, FIRST_TICKET, first_response_at=START + timedelta(minutes=3))
                    await seed_ticket(connection, SECOND_TICKET)
            yield {"db_engine": engine}
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def verified_session(request: Request, call_next):
        request.state.request_id = REQUEST_ID
        if role is not None:
            request.state.company_id = COMPANY
            request.state.role = role
        return await call_next(request)

    app.include_router(router)
    return app


@pytest.mark.parametrize(("method", "path"), [("GET", f"{PREFIX}/{FIRST_TICKET}/sla"), ("POST", BATCH)])
@pytest.mark.parametrize(
    ("role", "status", "code"),
    [(None, 401, "UNAUTHORIZED"), ("client", 403, "ACCESS_DENIED")],
)
def test_routes_fail_closed_without_an_allowed_session(method: str, path: str, role, status: int, code: str) -> None:
    with TestClient(app_with_test_session(role=role)) as client:
        response = client.request(method, path)

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert response.headers["X-Request-Id"] == str(REQUEST_ID)
    if status == 401:
        assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize("role", ["admin", "operator_l1", "operator_l2"])
def test_all_allowed_roles_may_read_statuses(role: str) -> None:
    with TestClient(app_with_test_session(role=role)) as client:
        single = client.get(f"{PREFIX}/{FIRST_TICKET}/sla")
        batch = client.post(BATCH, json={"ticket_ids": [str(FIRST_TICKET)]})

    for response in (single, batch):
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_invalid_path_uuid_reports_ticket_id_field() -> None:
    with TestClient(app_with_test_session()) as client:
        response = client.get(f"{PREFIX}/typo/sla")

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert set(error["details"]["fields"]) == {"ticket_id"}


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (b'{"ticket_ids":[', "body"),
        (b'{"ticket_ids":["typo"]}', "ticket_ids.0"),
        (b"{}", "ticket_ids"),
    ],
)
def test_invalid_batch_reports_the_error_location(body: bytes, field: str) -> None:
    with TestClient(app_with_test_session()) as client:
        response = client.post(BATCH, content=body, headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["request_id"] == str(REQUEST_ID)
    assert set(error["details"]["fields"]) == {field}


def test_empty_batch_needs_no_database() -> None:
    with TestClient(app_with_test_session()) as client:
        response = client.post(BATCH, json={"ticket_ids": []})

    assert response.status_code == 200
    assert response.json() == {"items": [], "not_found": []}


def test_b6_and_b7_read_saved_statuses_for_the_verified_company(migrated_database_dsn: str) -> None:
    headers = {"X-Company-Id": str(OTHER_COMPANY)}
    with TestClient(app_with_test_session(dsn=migrated_database_dsn, role="operator_l1")) as client:
        single = client.get(f"{PREFIX}/{FIRST_TICKET}/sla", headers=headers)
        batch = client.post(
            BATCH, headers=headers,
            json={"ticket_ids": [str(ticket_id) for ticket_id in [
                SECOND_TICKET, FOREIGN_TICKET, FIRST_TICKET, MISSING_TICKET, SECOND_TICKET,
            ]]},
        )
        foreign, missing = [
            client.get(f"{PREFIX}/{ticket_id}/sla")
            for ticket_id in [FOREIGN_TICKET, MISSING_TICKET]
        ]

    assert single.status_code == 200
    assert single.headers["X-Request-Id"] == str(REQUEST_ID)
    item = single.json()
    assert item["ticket_id"] == str(FIRST_TICKET)
    assert item["escalation_level"] == "l1"
    assert item["frt"]["actual_minutes"] == 3
    assert item["frt"]["remaining_working_minutes"] is None
    assert datetime.fromisoformat(item["ttr"]["deadline_at"]) == START + timedelta(minutes=20)

    assert batch.status_code == 200
    payload = batch.json()
    assert [entry["ticket_id"] for entry in payload["items"]] == [
        str(SECOND_TICKET), str(FIRST_TICKET), str(SECOND_TICKET),
    ]
    assert len({entry["calculated_at"] for entry in payload["items"]}) == 1
    assert payload["not_found"] == [str(FOREIGN_TICKET), str(MISSING_TICKET)]

    for response, ticket_id in [(foreign, FOREIGN_TICKET), (missing, MISSING_TICKET)]:
        assert response.status_code == 404
        assert response.json()["error"] == {
            "code": "TICKET_NOT_FOUND",
            "message": "Ticket not found",
            "details": {"ticket_id": str(ticket_id)},
            "request_id": str(REQUEST_ID),
        }
