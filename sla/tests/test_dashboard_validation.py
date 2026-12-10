from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from dashboard_queries import DashboardFilters
from dashboard_validation import (
    CSATQuery,
    DashboardQuery,
    DashboardQueryError,
    OverviewQuery,
    TimeseriesQuery,
    validate_dashboard_query,
)
from ticket_state import TicketStatus

FROM = datetime(2026, 12, 8, 9, tzinfo=UTC)
TO = FROM + timedelta(days=1)
PERIOD = {"from": FROM.isoformat(), "to": TO.isoformat()}
OPERATOR = UUID(int=1900)


@pytest.mark.parametrize("model", (OverviewQuery, TimeseriesQuery, CSATQuery))
def test_dashboard_query_builds_company_agnostic_filters(model: type[DashboardQuery]) -> None:
    params = {
        "from": "2026-12-08T12:00:00+03:00",
        "to": "2026-12-09T09:00:00Z",
        "operator_id": str(OPERATOR),
        "status": "closed",
        "company_id": str(UUID(int=999)),
    }
    if model is TimeseriesQuery:
        params.update(metric="tickets_created", granularity="week")

    query = validate_dashboard_query(model, params)
    filters = query.to_filters()
    assert filters == DashboardFilters(FROM, TO, TicketStatus.CLOSED, OPERATOR)
    assert filters.from_at.tzinfo is UTC and filters.to_at.tzinfo is UTC
    assert "company_id" not in query.model_dump()


def test_overview_defaults_to_daily_granularity() -> None:
    assert validate_dashboard_query(OverviewQuery, PERIOD).granularity == "day"


@pytest.mark.parametrize(
    ("updates", "field"),
    [
        ({"from": "2026-12-08T09:00:00"}, "from"),
        ({"to": "2026-12-09"}, "to"),
        ({"from": "1796720400"}, "from"),
        ({"operator_id": "not-a-uuid"}, "operator_id"),
        ({"status": "unknown"}, "status"),
        ({"granularity": "hour"}, "granularity"),
        ({"to": "2026-12-07T09:00:00Z"}, "to"),
    ],
)
def test_overview_reports_invalid_fields_with_the_public_query_names(
    updates: dict[str, str], field: str,
) -> None:
    with pytest.raises(DashboardQueryError) as error:
        validate_dashboard_query(OverviewQuery, {**PERIOD, **updates})

    assert set(error.value.fields) == {field}
    assert error.value.fields[field]


def test_timeseries_requires_supported_metric_and_granularity() -> None:
    with pytest.raises(DashboardQueryError) as missing:
        validate_dashboard_query(TimeseriesQuery, PERIOD)
    assert set(missing.value.fields) == {"metric", "granularity"}

    with pytest.raises(DashboardQueryError) as invalid:
        validate_dashboard_query(
            TimeseriesQuery, {**PERIOD, "metric": "avg_response_minutes", "granularity": "month"},
        )
    assert set(invalid.value.fields) == {"metric"}


def test_filter_period_requires_both_bounds_and_accepts_zero_length() -> None:
    with pytest.raises(DashboardQueryError) as error:
        validate_dashboard_query(CSATQuery, {})
    assert set(error.value.fields) == {"from", "to"}

    q = validate_dashboard_query(CSATQuery, {"from": PERIOD["from"], "to": PERIOD["from"]})
    assert q.to_filters().from_at == q.to_filters().to_at


def test_filter_period_accepts_the_configured_limit_but_rejects_longer_ranges() -> None:
    query = validate_dashboard_query(OverviewQuery, PERIOD, max_period_days=1)
    assert query.to_filters().to_at == TO

    too_late = TO + timedelta(microseconds=1)
    with pytest.raises(DashboardQueryError) as error:
        validate_dashboard_query(
            OverviewQuery, {**PERIOD, "to": too_late.isoformat()}, max_period_days=1,
        )
    assert set(error.value.fields) == {"to"}


def test_filter_period_uses_366_days_by_default() -> None:
    at_limit = FROM + timedelta(days=366)
    assert validate_dashboard_query(OverviewQuery, {**PERIOD, "to": at_limit.isoformat()})
    with pytest.raises(DashboardQueryError):
        validate_dashboard_query(
            OverviewQuery, {**PERIOD, "to": (at_limit + timedelta(seconds=1)).isoformat()},
        )
