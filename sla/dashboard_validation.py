import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, BeforeValidator, Field, ValidationError

from dashboard_queries import DashboardFilters, DashboardGranularity, DashboardMetric
from ticket_state import TicketStatus


_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
    re.IGNORECASE,
)


def _validate_timestamp(value: object) -> object:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError("Use an ISO 8601 date-time with a UTC offset")
    try:
        return datetime.fromisoformat(value.upper()).astimezone(UTC)
    except (ValueError, OverflowError):
        raise ValueError("Date-time is outside the supported UTC range") from None


type QueryTimestamp = Annotated[AwareDatetime, BeforeValidator(_validate_timestamp)]


class DashboardQuery(BaseModel):
    from_at: QueryTimestamp = Field(alias="from")
    to_at: QueryTimestamp = Field(alias="to")
    status: TicketStatus | None = None
    operator_id: UUID | None = None

    def to_filters(self) -> DashboardFilters:
        return DashboardFilters(
            from_at=self.from_at,
            to_at=self.to_at,
            status=self.status,
            operator_id=self.operator_id,
        )


class OverviewQuery(DashboardQuery):
    granularity: DashboardGranularity = "day"


class TimeseriesQuery(DashboardQuery):
    metric: DashboardMetric
    granularity: DashboardGranularity


class CSATQuery(DashboardQuery):
    pass


class DashboardQueryError(ValueError):
    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__("Invalid dashboard query")
        self.fields = fields


def validate_dashboard_query[QueryT: DashboardQuery](
    model: type[QueryT], params: Mapping[str, str], *, max_period_days: int = 366,
) -> QueryT:
    """Validate route query parameters and report errors by public parameter name."""
    try:
        query = model.model_validate(params)
    except ValidationError as error:
        raise DashboardQueryError({
            str(issue["loc"][0]): issue["msg"]
            for issue in error.errors(include_url=False, include_context=False, include_input=False)
        }) from None

    period = query.to_at - query.from_at
    if period < timedelta():
        raise DashboardQueryError({"to": "Must be on or after from"})
    if period > timedelta(days=max_period_days):
        raise DashboardQueryError({"to": f"The reporting period must not exceed {max_period_days} days"})
    return query
