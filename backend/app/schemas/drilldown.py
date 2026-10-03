"""Public contract for the drill-down API.

These models *are* the contract. FastAPI publishes them in the OpenAPI document
at /docs, which is how a second dashboard learns what it can drill into and how
to render the result — without hardcoding a single KPI name. Field names are
depended on by external consumers: add fields freely, rename none.

The two shapes:

    GET /api/v1/drilldown/catalog      -> DrillCatalog   (what is drillable)
    GET /api/v1/drilldown/{kpi_key}    -> DrillResponse  (the rows behind one KPI)

A client renders a complete drill-down table from `columns` + `row_link` + `rows`
without knowing which KPI it is looking at.
"""
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

# A KPI drills to one of four levels — see `row_type` on DrillKpiSpec.
RowType = Literal["trip", "entity", "event", "aggregate"]
# Which engine answers: the pandas TTA analytics frame, the raw-SQL fleet
# tables, the Trips board's own SQL over tta_trips, or the waypoint registry.
Source = Literal["tta", "fleet", "tta_sql", "registry", "network", "hotspots", "events", "fence"]
# `exceptions` = only the rows that hurt the KPI; `all` = the full denominator.
Mode = Literal["exceptions", "all"]
Order = Literal["asc", "desc"]
Align = Literal["left", "right"]
# Rendering hint so a client can format a cell without inspecting values.
ColumnType = Literal["string", "number", "hours", "km", "percent", "datetime", "bool", "int"]
# `api` rows come from this endpoint; `client` rows are already held by the
# caller (per-trip GPS/stop arrays) and are described here only for consistency.
Served = Literal["api", "client"]


class DrillColumn(BaseModel):
    """One column of a drill-down table, as the server wants it displayed."""
    key: str
    label: str
    align: Align = "left"
    type: ColumnType = "string"


class DrillKpiSpec(BaseModel):
    """Everything a client needs to offer a drill-down for one KPI."""
    key: str = Field(description="Stable KPI id; matches the field name the aggregate endpoint emits.")
    title: str
    surface: str = Field(description="Which board this KPI appears on: analytics | fleet | trip | network.")
    source: Source
    row_type: RowType
    served: Served = "api"
    default_mode: Mode = "exceptions"
    exception_label: Optional[str] = Field(
        default=None, description="Header to show when mode=exceptions, e.g. 'Trips that missed ETA'.")
    all_label: Optional[str] = None
    sort: Optional[str] = None
    order: Order = "desc"
    filters: list[str] = Field(default_factory=list,
                               description="Query params this KPI accepts, beyond mode/limit/offset/sort/order.")
    columns: list[DrillColumn] = Field(default_factory=list)
    row_link: Optional[str] = Field(
        default=None, description="URL template with {column} placeholders, e.g. '/trips/{trip_id}'.")
    scoped_available: bool = Field(
        default=True,
        description="False when the underlying table has no consignor dimension, so a "
                    "consignor-scoped caller deliberately gets an empty result rather than a leak.")
    definition: Optional[str] = Field(
        default=None, description="How the KPI is computed — mirrors the UI's eye explainer.")


class DrillCatalog(BaseModel):
    kpis: list[DrillKpiSpec]


class DrillResponse(BaseModel):
    """The rows behind one KPI, plus enough metadata to render and paginate them."""
    kpi_key: str
    title: str
    mode: Mode
    row_type: RowType
    total: int = Field(description="The KPI's own denominator over these filters — must equal the tile.")
    matched: int = Field(description="Rows after the exception mask (== total when mode=all).")
    returned: int = Field(description="Rows in this page.")
    limit: int
    offset: int
    sort: Optional[str] = None
    order: Order = "desc"
    columns: list[DrillColumn]
    row_link: Optional[str] = None
    exception_label: Optional[str] = None
    rows: list[dict[str, Any]]
    note: Optional[str] = Field(
        default=None, description="Set when the result is deliberately empty or truncated, so a "
                                  "client can explain why instead of showing a blank table.")
