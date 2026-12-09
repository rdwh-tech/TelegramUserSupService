from collections.abc import Mapping
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, BeforeValidator, Field

from dashboard_queries import DashboardFilters, DashboardGranularity, DashboardMetric
from ticket_state import TicketStatus


def _validate_timestamp(value: object) -> object:
    raise NotImplementedError


type QueryTimestamp = Annotated[AwareDatetime, BeforeValidator(_validate_timestamp)]


class DashboardQuery(BaseModel):
    from_at: QueryTimestamp = Field(alias="from")
    to_at: QueryTimestamp = Field(alias="to")
    status: TicketStatus | None = None
    operator_id: UUID | None = None

    def to_filters(self) -> DashboardFilters:
        raise NotImplementedError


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
    raise NotImplementedError
