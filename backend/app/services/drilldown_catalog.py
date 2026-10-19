"""The drill-down catalog — one declarative entry per drillable KPI.

This module is the single source of truth behind both halves of the drill-down
feature: it drives `GET /api/v1/drilldown/catalog` (what a client may drill into)
and `GET /api/v1/drilldown/{kpi_key}` (the rows themselves). No drill definition
lives in a frontend file, so a second dashboard gets the same drill-downs for
free by reading the catalog.

Two invariants keep the numbers honest:

1. **Keys mirror the aggregate endpoints.** `analytics.otd_pct` is the drill for
   the `otd_pct` field `_kpi_block` already emits; `fleet.total_trips` is the
   drill for `FleetSummary.total_trips`. A KPI and its drill cannot drift apart
   without the key going missing, which the tests catch.
2. **Same filters in, same denominator out.** Every spec is executed against the
   *same* filtered set as its KPI, so `DrillResponse.total` always equals the
   tile the user clicked.

Keys are namespaced `<surface>.<field>` because the same field name means
different things on different boards (`avg_speed_kmph` is a fleet-wide mean on
the Dashboard and a TTA-frame mean on Analytics). `resolve_key` also accepts a
bare field name when it is unambiguous, so `/drilldown/otd_pct` works too.

Rule 1 — exceptions first: `mask` narrows to the rows that *hurt* the KPI, and
`sort`/`order` put the worst offender on top. `mode=all` drops the mask.
"""
from dataclasses import dataclass, field
from typing import Callable, Optional

import pandas as pd

# ----------------------------------------------------------------------
# Column presets
# ----------------------------------------------------------------------
# A drill table shows enough context to identify the row, then the column that
# drives the KPI. Keep the base narrow — the driver column is what the user came
# for, and a 12-column table buries it.


def _c(key: str, label: str, align: str = "left", type_: str = "string") -> dict:
    return {"key": key, "label": label, "align": align, "type": type_}


# TTA analytics frame (tta_trips + tta_trip_metrics, see tta_dashboard._LOAD_SQL)
TTA_TRIP_BASE = [
    _c("trip_id", "Trip"),
    _c("dept_dt", "Departed", type_="datetime"),
    _c("transporter", "Transporter"),
    _c("destination", "Destination"),
    _c("vehicle_no", "Vehicle"),
]
TTA_TRIP_LINK = "/trips/{trip_id}"

# Legacy fleet stack (trips + drivers/vehicles/locations)
FLEET_TRIP_BASE = [
    _c("dispatch_entry_no", "Trip"),
    _c("trip_start", "Departed", type_="datetime"),
    _c("driver_name", "Driver"),
    _c("vehicle", "Vehicle"),
    _c("destination", "To"),
]
FLEET_TRIP_LINK = "/trips/{dispatch_entry_no}"

# Trips board (raw tta_trips columns — the list page's own KPI block)
TTA_SQL_BASE = [
    _c("i_trip_no", "Trip"),
    _c("dt_trip_start", "Departed", type_="datetime"),
    _c("s_trans_name", "Transporter"),
    _c("s_dest_node_name", "Destination"),
    _c("s_asset_id", "Vehicle"),
]
TTA_SQL_LINK = "/trips/{i_trip_no}"

# Grouped entity rows (svc.group_summary output, renamed to `name`)
ENTITY_BASE = [
    _c("name", "Name"),
    _c("trips", "Trips", "right", "int"),
    _c("otd_pct", "OTD %", "right", "percent"),
    _c("avg_transit_hours", "Avg transit", "right", "hours"),
    _c("total_km", "Distance", "right", "km"),
]

# The filter params the TTA engine honours — mirrors dashboard_filters() and
# tta_dashboard.apply_filters(). Advertised so a client knows what it may send.
TTA_FILTERS = [
    "date_from", "date_to", "transporters", "destinations", "vehicle_categories",
    "own_market", "consignors", "consignees", "vehicles", "drivers",
    "device_types", "asset_makes", "delivery_status", "trip_status",
    "trip_scopes",
]
FLEET_FILTERS = ["date_from", "date_to"]
# The Trips board filters by free text and lifecycle status, not by the
# analytics filter bar — so its drills advertise a different param set.
TRIPS_FILTERS = ["search", "status", "date_from", "date_to", "trip_scope"]

# group_summary() groups on any frame column; the public /group route whitelists
# GROUP_FIELDS. The catalog picks its own `by`, so it may also group on
# vehicle_no / driver_name, which are frame columns but not public group fields.
DRILL_GROUP_FIELDS = {
    "transporter", "destination", "vehicle_category", "own_market", "consignor",
    "consignee", "ship_to_site", "device_type", "origin", "vehicle_no", "driver_name",
}


@dataclass(frozen=True)
class DrillSpec:
    """How to produce, sort and render the rows behind one KPI."""
    key: str
    title: str
    surface: str                       # analytics | fleet | trip | network
    source: str                        # tta | fleet
    row_type: str                      # trip | entity | event | aggregate
    columns: list                      # list[dict] -> DrillColumn
    row_link: Optional[str] = None
    sort: Optional[str] = None
    order: str = "desc"
    served: str = "api"
    # The set the KPI's own aggregate runs over — its denominator, and therefore
    # `DrillResponse.total`. This is NOT always every filtered trip: `_otd` drops
    # NaN before averaging, so OTD is a share of trips *with a delivery outcome*.
    # Get this wrong and the drawer disagrees with the tile it opened from.
    denominator: Optional[Callable[[pd.DataFrame], pd.Series]] = None
    sql_denominator: Optional[tuple] = None
    # An always-applied WHERE fragment describing the population the KPI is
    # defined on, independent of nulls. Entity-detail pages read pre-aggregated
    # `*_summary` tables, which are built from a filtered subset of `trips` —
    # without this the drawer shows 1057 trips under a tile that says 786.
    sql_base: Optional[tuple] = None
    # The subset of the denominator that *hurts* the KPI (Rule 1). None means the
    # KPI has no failing subset — the drill's value is the worst-first ordering,
    # so no exceptions/all toggle is offered.
    mask: Optional[Callable[[pd.DataFrame], pd.Series]] = None
    # Fleet: an extra (clause, params) WHERE fragment with the same meaning.
    sql_mask: Optional[tuple] = None
    # Trips board (source tta_sql): "trip" = one row per trip; "delivery" = one
    # row per eTrans record via core.sql.TTA_DELIVERY_JOIN (alias m).
    sql_grain: str = "trip"
    # Fleet: total/matched as COUNT(DISTINCT this) instead of COUNT(*) — a
    # trip count over per-delivery rows.
    sql_count_distinct: Optional[str] = None
    exception_label: Optional[str] = None
    all_label: Optional[str] = None
    group_by: Optional[str] = None     # required when row_type == "entity"
    # Event drills (row_type == "event"): which per-subject dataset the rows come
    # from, the subject they hang off, and an optional row filter. The filter
    # takes the whole list so it can derive context — "peak driving hour" has to
    # work out which hour that was before it can select for it.
    dataset: Optional[str] = None
    subject: Optional[str] = None      # trip | waypoint
    event_filter: Optional[Callable[[list], list]] = None
    filters: list = field(default_factory=lambda: list(TTA_FILTERS))
    scoped_available: bool = True
    definition: Optional[str] = None

    @property
    def has_exceptions(self) -> bool:
        return (self.mask is not None or self.sql_mask is not None
                or self.event_filter is not None)


def _tta(key, title, *, row_type="trip", columns=None, extra=None, **kw) -> DrillSpec:
    """TTA-frame spec: base trip columns + this KPI's driver column(s)."""
    cols = columns if columns is not None else TTA_TRIP_BASE + list(extra or [])
    kw.setdefault("row_link", TTA_TRIP_LINK if row_type == "trip" else None)
    return DrillSpec(key=f"analytics.{key}", title=title, surface="analytics",
                     source="tta", row_type=row_type, columns=cols, **kw)


# The exact population the `*_summary` tables are built from — see BASE_WHERE in
# services/data_migration.py:refresh_all_summaries. Entity-detail KPIs read those
# tables, so their drills must count the same trips.
SUMMARY_BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
                "AND t.trip_duration_minutes > 0", [])

ENTITY_TRIP_BASE = [
    _c("dispatch_entry_no", "Trip"),
    _c("trip_start", "Departed", type_="datetime"),
    _c("origin", "From"),
    _c("destination", "To"),
]


def _entity(key, title, *, row_type="trip", columns=None, extra=None, **kw) -> DrillSpec:
    """Entity-detail spec (driver / vehicle / route pages), scoped by
    subject_type + subject_id and restricted to the summary population."""
    cols = columns if columns is not None else ENTITY_TRIP_BASE + list(extra or [])
    kw.setdefault("row_link", FLEET_TRIP_LINK if row_type == "trip" else None)
    kw.setdefault("filters", list(FLEET_FILTERS))
    kw.setdefault("sql_base", SUMMARY_BASE)
    return DrillSpec(key=f"entity.{key}", title=title, surface="entity",
                     source="fleet", row_type=row_type, columns=cols, **kw)


# ---- Event datasets (one trip's, or one waypoint's, own records) ----------
GPS_COLS = [
    _c("dt_message", "Time", type_="datetime"),
    _c("s_status", "Status"),
    _c("i_speed", "Speed (km/h)", "right", "int"),
    _c("s_wpnt1", "Near"),
    _c("cum_km", "Cum. distance", "right", "km"),
]
STOP_COLS = [
    _c("start", "From", type_="datetime"),
    _c("minutes", "Duration (min)", "right", "int"),
    _c("reason", "Classified as"),
    _c("near", "Location"),
    _c("rule", "Rule"),
]
VISIT_COLS = [
    _c("waypoint", "Waypoint"),
    _c("state", "State"),
    _c("arrive", "Arrive", type_="datetime"),
    _c("dwell_min", "Dwell (min)", "right", "int"),
    _c("cum_km", "Cum. distance", "right", "km"),
]
WP_VISIT_COLS = [
    _c("vehicle", "Vehicle"),
    _c("route", "Route"),
    _c("driver", "Driver"),
    _c("first_ping", "Arrived", type_="datetime"),
    _c("stopped_min", "Stood here (min)", "right", "int"),
]


def _event(key, title, *, dataset, columns, subject="trip", surface="trip", **kw) -> DrillSpec:
    """Per-trip / per-waypoint event spec. Always needs a subject; the executor
    enforces record-level tenancy before returning anything."""
    kw.setdefault("filters", [])
    return DrillSpec(key=f"{'waypoint' if subject == 'waypoint' else 'trip'}.{key}",
                     title=title, surface=surface, source="events", row_type="event",
                     columns=columns, dataset=dataset, subject=subject,
                     row_link=kw.pop("row_link", None), **kw)


# Row predicates for the event specs.
def _moving(rows):  return [r for r in rows if r.get("is_moving")]
def _stopped(rows): return [r for r in rows if not r.get("is_moving")]


def _night(rows):
    return [r for r in rows if r.get("is_moving") and r.get("hour") is not None
            and (r["hour"] >= 22 or r["hour"] < 5)]


def _peak_hour(rows):
    """The KPI is "the hour this trip drove most", so the drill has to derive
    that hour from the trail before it can select for it."""
    moving = [r for r in rows if r.get("is_moving") and r.get("hour") is not None]
    if not moving:
        return []
    counts: dict = {}
    for r in moving:
        counts[r["hour"]] = counts.get(r["hour"], 0) + 1
    peak = max(counts, key=counts.get)
    return [r for r in moving if r["hour"] == peak]


def _unloading(rows):
    return [r for r in rows if "unload" in str(r.get("reason", "")).lower()
            or "detention" in str(r.get("reason", "")).lower()]


def _detained(rows):  return [r for r in rows if (r.get("stopped_min") or 0) > 0]
def _rolled_through(rows): return [r for r in rows if not (r.get("stopped_min") or 0) > 0]

# The plant board splits dwell into "inside the gate" and "yards outside it".
# Same category names the UI uses, so the two agree by construction.
IN_PLANT_CATS = {"Gate queue", "Weighbridge", "Loading / plant floor", "Inside plant"}
def _inside_plant(rows):  return [r for r in rows if r.get("category") in IN_PLANT_CATS]
def _outside_plant(rows): return [r for r in rows if r.get("category") not in IN_PLANT_CATS]


HOTSPOT_BASE = [
    _c("s_place_key", "Place"),
    _c("s_nearest_node", "Nearest node"),
    _c("d_score", "Score", "right", "number"),
    _c("i_stops", "Stops", "right", "int"),
    _c("i_vehicles", "Vehicles", "right", "int"),
    _c("d_median_dwell_min", "Median dwell (min)", "right", "int"),
]


def _hotspot(key, title, *, columns=None, extra=None, **kw) -> DrillSpec:
    """Hotspot-queue spec over gps_stop_clusters. The exception subset is the
    *visible* queue — low-support and amenity-adjacent clusters are filtered
    from the ranking but still counted by the tile, so `mode=all` reveals them."""
    cols = columns if columns is not None else HOTSPOT_BASE + list(extra or [])
    kw.setdefault("filters", [])
    kw.setdefault("exception_label", "The ranked queue (low-support and amenity clusters hidden)")
    kw.setdefault("all_label", "Every cluster, including those filtered from the queue")
    # Marker so the API offers the exceptions/all toggle; the predicate itself
    # lives in the executor because it is the same for every hotspot KPI.
    kw.setdefault("sql_mask", ("1=1", []))
    return DrillSpec(key=f"hotspots.{key}", title=title, surface="network",
                     source="hotspots", row_type="aggregate", columns=cols,
                     row_link=None, **kw)


NETWORK_BASE = [
    _c("waypoint", "Waypoint"),
    _c("state", "State"),
    _c("trips", "Trips", "right", "int"),
    _c("vehicles", "Vehicles", "right", "int"),
    _c("pings", "GPS pings", "right", "int"),
    _c("stopped_hours", "Standstill (h)", "right", "hours"),
]


def _network(key, title, *, columns=None, extra=None, **kw) -> DrillSpec:
    """GPS-network spec over gps_waypoint_agg. Unlike the registry this table
    carries cnr_id, so these drills work under a consignor scope."""
    cols = columns if columns is not None else NETWORK_BASE + list(extra or [])
    kw.setdefault("filters", [])
    return DrillSpec(key=f"network.{key}", title=title, surface="network",
                     source="network", row_type="aggregate", columns=cols,
                     row_link=None, **kw)


REGISTRY_BASE = [
    _c("s_wpnt", "Waypoint"),
    _c("s_state", "State"),
    _c("total_trips", "Trips", "right", "int"),
    _c("stopped_min", "Standstill (min)", "right", "int"),
    _c("avg_stop_min", "Avg stop (min)", "right", "int"),
]


def _registry(key, title, *, columns=None, extra=None, **kw) -> DrillSpec:
    """Waypoint-registry spec. The registry is fleet-wide with no consignor
    dimension, so these are explicitly unavailable under a consignor scope
    rather than silently leaking another tenant's patterns."""
    cols = columns if columns is not None else REGISTRY_BASE + list(extra or [])
    kw.setdefault("filters", ["search"])
    kw.setdefault("scoped_available", False)
    return DrillSpec(key=f"waypoints.{key}", title=title, surface="network",
                     source="registry", row_type="aggregate", columns=cols,
                     row_link=None, **kw)


# GET /trips/stats counts only trips with both a start and an arrival.
TRIPLIST_BASE = ("t.trip_start IS NOT NULL AND t.ata_in IS NOT NULL", [])


def _triplist(key, title, *, columns=None, extra=None, **kw) -> DrillSpec:
    """Trips-list board spec — the /trips/stats population."""
    cols = columns if columns is not None else FLEET_TRIP_BASE + list(extra or [])
    kw.setdefault("row_link", FLEET_TRIP_LINK)
    kw.setdefault("filters", list(FLEET_FILTERS))
    kw.setdefault("sql_base", TRIPLIST_BASE)
    return DrillSpec(key=f"triplist.{key}", title=title, surface="fleet",
                     source="fleet", row_type="trip", columns=cols, **kw)


def _trips(key, title, *, columns=None, extra=None, **kw) -> DrillSpec:
    """Trips-board spec: raw tta_trips columns, filtered by search/status."""
    cols = columns if columns is not None else TTA_SQL_BASE + list(extra or [])
    kw.setdefault("row_link", TTA_SQL_LINK)
    kw.setdefault("filters", list(TRIPS_FILTERS))
    return DrillSpec(key=f"trips.{key}", title=title, surface="trip",
                     source="tta_sql", row_type="trip", columns=cols, **kw)


def _fleet(key, title, *, row_type="trip", columns=None, extra=None, **kw) -> DrillSpec:
    cols = columns if columns is not None else FLEET_TRIP_BASE + list(extra or [])
    kw.setdefault("row_link", FLEET_TRIP_LINK if row_type == "trip" else None)
    kw.setdefault("filters", list(FLEET_FILTERS))
    return DrillSpec(key=f"fleet.{key}", title=title, surface="fleet",
                     source="fleet", row_type=row_type, columns=cols, **kw)


# ----------------------------------------------------------------------
# Masks — "which rows hurt this KPI?"
# ----------------------------------------------------------------------
# `is_on_time == 0` is the delayed set: the column is 1.0 / 0.0 / NaN, so `== 0`
# correctly excludes trips with no recorded delivery status rather than counting
# them as late (see tta_dashboard.load_df).

def _late(df):            return df["is_on_time"] == 0
# Legacy `trips` is one row per delivery (2026-10-18). A "Total Trips" drill
# counts DISTINCT trips over exactly the tile's population (so it always
# reconciles) and lists every drop of them, each with its own values. "Drop 1
# stands for the trip" does not hold: a trip can be in a population through its
# second drop only (drop 1 never recorded an arrival).
_TRIP_KEY = "t.trip_key"


def _notna(col):          return lambda df: df[col].notna()


def _one_per_trip(df):
    # lazy: tta_dashboard is imported by modules this catalog is imported from
    from backend.app.services.tta_dashboard import one_per_trip
    return one_per_trip(df)
def _positive(col):       return lambda df: df[col].fillna(0) > 0


# ----------------------------------------------------------------------
# The catalog
# ----------------------------------------------------------------------

_SPECS: list[DrillSpec] = [

    # ── Analytics · TTA frame — the 18 keys _kpi_block emits ────────────
    # The frame is one row per delivery (eTrans record). "Trips" counts distinct
    # trip numbers, so its drill keeps one row per trip (the trip's last
    # delivery to arrive) and still reconciles with the tile.
    _tta("trips", "Total Trips",
         denominator=lambda df: df.index.isin(_one_per_trip(df).index),
         sort="dept_dt", order="desc",
         all_label="Trips in the current filter",
         definition="COUNT(DISTINCT trip number) matching the current filters; "
                    "a multi-drop trip counts once."),

    _tta("deliveries", "Deliveries",
         sort="dept_dt", order="desc",
         all_label="Deliveries in the current filter",
         definition="COUNT(eTrans records) matching the current filters — one per "
                    "delivery, so a two-drop trip counts twice. Every average and "
                    "percentage on this board is taken over these rows."),

    _tta("otd_pct", "On-time Delivery",
         extra=[_c("delivery_delta_hours", "Delay (h)", "right", "hours"),
                _c("delivery_status", "Status")],
         # _otd() drops NaN, so the KPI's base is trips with a delivery outcome —
         # not every filtered trip. matched/total is then exactly (100 - otd_pct).
         denominator=_notna("is_on_time"),
         mask=_late, sort="delivery_delta_hours", order="desc",
         exception_label="Trips that missed their ETA",
         all_label="All trips with a delivery outcome",
         definition="on_time_deliveries / delivered_trips x 100, using the "
                    "provider's delivery status where present, else the sign of "
                    "the delivery delta."),

    _tta("avg_delay_when_late_hours", "Avg Delay When Late",
         extra=[_c("delivery_delta_hours", "Delay (h)", "right", "hours")],
         denominator=lambda df: _late(df) & df["delivery_delta_hours"].notna(),
         sort="delivery_delta_hours", order="desc",
         all_label="Late trips, worst delay first",
         definition="AVG(ata_dt - eta_dt) across late trips only."),

    _tta("avg_transit_hours", "Avg Transit",
         extra=[_c("transit_hours", "Transit (h)", "right", "hours"),
                _c("planned_transit_hours", "Planned (h)", "right", "hours")],
         denominator=_notna("transit_hours"), sort="transit_hours", order="desc",
         all_label="Slowest journeys first",
         definition="AVG(transit_hours) over trips with a recorded transit time."),

    _tta("median_transit_hours", "Median Transit",
         extra=[_c("transit_hours", "Transit (h)", "right", "hours"),
                _c("planned_transit_hours", "Planned (h)", "right", "hours")],
         denominator=_notna("transit_hours"), sort="transit_hours", order="desc",
         all_label="Slowest journeys first",
         definition="MEDIAN(transit_hours) — half of trips are faster."),

    _tta("avg_detention_hours", "Avg Detention",
         extra=[_c("detention_hours", "Detention (h)", "right", "hours")],
         denominator=_notna("detention_hours"), sort="detention_hours", order="desc",
         all_label="Longest detentions first",
         definition="AVG(detention_hours) — loading/unloading wait time."),

    _tta("avg_plant_vivo_hours", "Plant Vivo",
         extra=[_c("plant_vivo_hours", "In-plant (h)", "right", "hours")],
         denominator=_notna("plant_vivo_hours"), sort="plant_vivo_hours", order="desc",
         all_label="Longest in-plant dwell first",
         definition="AVG(plant_vivo_hours) — arrival at plant to dispatch."),

    _tta("avg_dispatch_lead_hours", "Dispatch Lead",
         extra=[_c("dispatch_lead_hours", "Lead (h)", "right", "hours")],
         denominator=_notna("dispatch_lead_hours"), sort="dispatch_lead_hours", order="desc",
         all_label="Longest booking-to-dispatch lead first",
         definition="AVG(dept_dt - booking_dt)."),

    _tta("speed_violations", "Speed Violations",
         extra=[_c("speed_violations", "Violations", "right", "int"),
                _c("avg_speed_kmph", "Avg speed", "right", "number")],
         mask=_positive("speed_violations"), sort="speed_violations", order="desc",
         exception_label="Trips with at least one speed violation",
         definition="SUM(speed_violations)."),

    _tta("avg_violations_per_trip", "Speed Alerts / Trip",
         extra=[_c("speed_violations", "Violations", "right", "int"),
                _c("avg_speed_kmph", "Avg speed", "right", "number")],
         mask=_positive("speed_violations"), sort="speed_violations", order="desc",
         denominator=lambda df: df["has_violation_data"],
         exception_label="Trips with at least one speed violation",
         definition="SUM(speed_violations) / trips that report violation telemetry."),

    _tta("gps_compliance_pct", "GPS Compliance",
         extra=[_c("gps_uptime", "Uptime %", "right", "percent"),
                _c("device_type", "Device")],
         denominator=_notna("gps_uptime"), sort="gps_uptime", order="asc",
         mask=lambda df: df["gps_uptime"] < 90,
         exception_label="Trips under 90% GPS uptime", all_label="Lowest GPS uptime first",
         definition="Trips with gps_uptime_pct >= 90 / trips with a gps_uptime_pct x 100. "
                    "Exceptions = trips under 90% (the default target)."),

    _tta("avg_gps_uptime", "GPS Uptime",
         extra=[_c("gps_uptime", "Uptime %", "right", "percent"),
                _c("device_type", "Device")],
         denominator=_notna("gps_uptime"), sort="gps_uptime", order="asc",
         all_label="Worst tracking coverage first",
         definition="AVG(gps_uptime_pct) — share of the journey with live GPS."),

    _tta("avg_speed_kmph", "Avg Speed",
         extra=[_c("avg_speed_kmph", "Avg speed", "right", "number"),
                _c("distance_km", "Distance", "right", "km")],
         denominator=_notna("avg_speed_kmph"), sort="avg_speed_kmph", order="desc",
         all_label="Fastest trips first",
         definition="AVG(distance_km / moving_hours), capped at 110 km/h."),

    _tta("total_km", "Total Distance",
         extra=[_c("distance_km", "Distance", "right", "km")],
         denominator=_notna("distance_km"), sort="distance_km", order="desc",
         all_label="Longest hauls first",
         definition="SUM(distance_km)."),

    _tta("avg_km_per_trip", "Avg Distance / Trip",
         extra=[_c("distance_km", "Distance", "right", "km")],
         denominator=_notna("distance_km"), sort="distance_km", order="desc",
         all_label="Longest hauls first",
         definition="AVG(distance_km)."),

    _tta("market_share_pct", "Market Share",
         extra=[_c("own_market", "Own / Market")],
         mask=lambda df: df["own_market"] == "Market",
         sort="dept_dt", order="desc",
         denominator=_notna("own_market"),
         exception_label="Trips run by market (hired) vehicles",
         definition="market_trips / trips with own/market recorded x 100."),

    # Entity counts — Rule 2: these resolve to the grouped entity table.
    _tta("transporters", "Active Transporters", row_type="entity",
         group_by="transporter", columns=ENTITY_BASE,
         row_link="/transporters/{name}", sort="trips", order="desc",
         all_label="Carriers in this window, busiest first",
         definition="COUNT(DISTINCT transporter)."),

    _tta("vehicles", "Unique Vehicles", row_type="entity",
         group_by="vehicle_no",
         columns=[_c("name", "Vehicle"), _c("trips", "Trips", "right", "int"),
                  _c("otd_pct", "OTD %", "right", "percent"),
                  _c("total_km", "Distance", "right", "km"),
                  _c("speed_violations", "Violations", "right", "int")],
         sort="trips", order="desc",
         all_label="Vehicles in this window, busiest first",
         definition="COUNT(DISTINCT vehicle_no)."),

    _tta("destinations", "Destinations Served", row_type="entity",
         group_by="destination",
         columns=[_c("name", "Destination"), _c("trips", "Trips", "right", "int"),
                  _c("otd_pct", "OTD %", "right", "percent"),
                  _c("avg_transit_hours", "Avg transit", "right", "hours"),
                  _c("avg_distance_km", "Avg distance", "right", "km")],
         sort="trips", order="desc",
         all_label="Destinations served, busiest first",
         definition="COUNT(DISTINCT destination)."),

    # ── Main Dashboard · fleet stack — the 6 FleetSummary fields ────────
    _fleet("total_trips", "Total Trips",
           sql_count_distinct=_TRIP_KEY,
           sort="trip_start", order="desc",
           all_label="Trips in the selected range (each drop listed)",
           definition="COUNT(DISTINCT trip) WHERE trip_start in [from, to]; a multi-drop trip counts once."),

    _fleet("total_deliveries", "Deliveries",
           sort="trip_start", order="desc",
           all_label="Deliveries in the selected range",
           definition="COUNT(eTrans records) WHERE trip_start in [from, to] — one per drop."),

    _fleet("eta_success_rate", "ETA Success Rate",
           extra=[_c("eta_met", "ETA met", "right", "bool")],
           # COUNT(t.eta_met) ignores NULLs, so the rate's base is trips with a
           # recorded ETA outcome — mirror that or the drawer won't reconcile.
           sql_denominator=("t.eta_met IS NOT NULL", []),
           sql_mask=("t.eta_met = 0", []),
           sort="trip_start", order="desc",
           exception_label="Trips that missed their ETA",
           all_label="All trips with an ETA outcome",
           definition="SUM(eta_met = 1) / COUNT(eta_met) x 100."),

    _fleet("total_distance_km", "Total Distance",
           extra=[_c("trip_km", "Distance", "right", "km")],
           sql_denominator=("t.trip_km IS NOT NULL", []),
           sort="trip_km", order="desc",
           all_label="Longest hauls first",
           definition="SUM(trip_km)."),

    _fleet("avg_speed_kmph", "Avg Speed",
           extra=[_c("avg_speed_kmph", "Avg speed", "right", "number"),
                  _c("trip_km", "Distance", "right", "km")],
           sql_denominator=("t.avg_speed_kmph IS NOT NULL", []),
           sort="avg_speed_kmph", order="desc",
           all_label="Fastest trips first",
           definition="AVG over trips of trip_km / (ata_in - trip_start) h — "
                      "door-to-door, halts included; not moving speed."),

    _fleet("total_drivers", "Active Drivers", row_type="entity",
           group_by="driver",
           columns=[_c("driver_name", "Driver"), _c("driver_mobile", "Mobile"),
                    _c("total_trips", "Trips", "right", "int"),
                    _c("eta_success_rate", "ETA %", "right", "percent"),
                    _c("total_distance_km", "Distance", "right", "km")],
           row_link="/drivers/{driver_id}", sort="total_trips", order="desc",
           all_label="Drivers with a trip in range, busiest first",
           definition="COUNT(DISTINCT driver_id) with at least one trip in range."),

    # ── One trip's own trail (row_type: event) ──────────────────────────
    # These back every KPI on the trip detail and trip analysis boards. All need
    # ?subject_type=trip&subject_id=<i_trip_no>.
    _event("gps_pings", "GPS Pings", dataset="gps", columns=GPS_COLS,
           sort="dt_message", order="asc",
           all_label="Every point reported for this trip",
           definition="COUNT(gps pings) recorded for the trip."),

    _event("transit", "Transit Time", dataset="gps", columns=GPS_COLS,
           sort="dt_message", order="asc",
           all_label="The trail in order, oldest first",
           definition="Elapsed time from first to last recorded ping."),

    _event("distance", "Distance", dataset="gps", columns=GPS_COLS,
           sort="cum_km", order="desc",
           all_label="The trail, furthest along the route first",
           definition="Cumulative distance along the GPS trail."),

    _event("speed", "Speed", dataset="gps", columns=GPS_COLS,
           sort="i_speed", order="desc",
           all_label="Track points, fastest first",
           definition="Speed recorded at each point; the KPI reports the peak and mean."),

    _event("moving", "Moving Time", dataset="gps", columns=GPS_COLS,
           event_filter=_moving, sort="i_speed", order="desc",
           exception_label="Points recorded while the vehicle was moving",
           all_label="Every point on the trail",
           definition="Time the vehicle was in motion."),

    _event("stoppage", "Stoppage", dataset="gps", columns=GPS_COLS,
           event_filter=_stopped, sort="dt_message", order="asc",
           exception_label="Points recorded while the vehicle was stationary",
           all_label="Every point on the trail",
           definition="Time the vehicle stood still."),

    _event("night_driving", "Night Driving", dataset="gps", columns=GPS_COLS,
           event_filter=_night, sort="dt_message", order="asc",
           exception_label="Moving points between 22:00 and 04:59",
           all_label="Every point on the trail",
           definition="Share of moving time between 22:00 and 04:59."),

    _event("peak_hour", "Peak Driving Hour", dataset="gps", columns=GPS_COLS,
           event_filter=_peak_hour, sort="dt_message", order="asc",
           exception_label="Moving points in this trip's busiest hour",
           all_label="Every point on the trail",
           definition="The clock hour with the most moving pings."),

    _event("stops", "Stops", dataset="stops", columns=STOP_COLS,
           sort="minutes", order="desc",
           all_label="Every detected stop, longest first",
           definition="Stops detected from the GPS trail, classified by rule."),

    _event("detention", "Detention", dataset="stops", columns=STOP_COLS,
           event_filter=_unloading, sort="minutes", order="desc",
           exception_label="Stops classified as unloading or detention",
           all_label="Every detected stop",
           definition="Time spent in unloading / detention stops."),

    _event("stop_reasons", "Stop Reasons", dataset="stop_reasons",
           columns=[_c("reason", "Reason"), _c("count", "Stops", "right", "int"),
                    _c("total_min", "Total (min)", "right", "int"),
                    _c("avg_min", "Avg (min)", "right", "int"),
                    _c("share_pct", "Share", "right", "percent")],
           sort="total_min", order="desc",
           all_label="How the stopped time was classified",
           definition="Stopped minutes grouped by classification rule."),

    _event("overspeed", "Over-speed Segments", dataset="overspeed",
           columns=[_c("start", "From", type_="datetime"), _c("end", "To", type_="datetime"),
                    _c("minutes", "Duration (min)", "right", "number"),
                    _c("peak_kph", "Peak (km/h)", "right", "int"),
                    _c("near", "Near")],
           sort="peak_kph", order="desc",
           all_label="Stretches above the speed threshold, fastest first",
           definition="Consecutive pings above the over-speed threshold."),

    _event("visits", "Waypoint Visits", dataset="visits", columns=VISIT_COLS,
           sort="dwell_min", order="desc",
           all_label="The corridor visit timeline, longest dwell first",
           definition="Consecutive pings consolidated into corridor visits."),

    _event("crossings", "Border Crossings", dataset="crossings",
           columns=[_c("from_state", "From"), _c("to_state", "To"),
                    _c("ts", "When", type_="datetime"),
                    _c("cum_km", "Cum. distance", "right", "km"), _c("near", "Near")],
           sort="cum_km", order="asc",
           all_label="State-to-state transitions along the route",
           definition="COUNT(state changes) along the trail."),

    _event("cost", "Trip Cost", dataset="cost",
           columns=[_c("item", "Component"), _c("amount", "Amount (Rs)", "right", "int"),
                    _c("basis", "Basis")],
           sort=None,
           all_label="How the trip cost was built up",
           definition="Modelled fuel + driver cost for the trip."),

    _event("plant_stations", "In-Plant Delay", dataset="stations",
           columns=[_c("waypoint", "Station"), _c("category", "Category"),
                    _c("dwell_min", "Dwell (min)", "right", "int"),
                    _c("dist_from_origin_km", "From origin", "right", "km"),
                    _c("arrive", "Arrive", type_="datetime")],
           sort="dwell_min", order="desc",
           all_label="Where the time went in and around the plant",
           definition="GPS-reconstructed dwell per station around the origin plant."),

    _event("plant_inside", "Inside Plant", dataset="stations",
           columns=[_c("waypoint", "Station"), _c("category", "Category"),
                    _c("dwell_min", "Dwell (min)", "right", "int"),
                    _c("dist_from_origin_km", "From origin", "right", "km"),
                    _c("arrive", "Arrive", type_="datetime")],
           event_filter=_inside_plant, sort="dwell_min", order="desc",
           exception_label="Gate, weighbridge and dock stations",
           all_label="Every station in the origin region",
           definition="Dwell at stations inside the plant gate."),

    _event("plant_outside", "At Yards / Outside", dataset="stations",
           columns=[_c("waypoint", "Station"), _c("category", "Category"),
                    _c("dwell_min", "Dwell (min)", "right", "int"),
                    _c("dist_from_origin_km", "From origin", "right", "km"),
                    _c("arrive", "Arrive", type_="datetime")],
           event_filter=_outside_plant, sort="dwell_min", order="desc",
           exception_label="Stations away from the plant gate",
           all_label="Every station in the origin region",
           definition="Dwell at stations outside the plant gate."),

    # ── One waypoint's visit history ────────────────────────────────────
    _event("visits", "Waypoint Visits", subject="waypoint", surface="network",
           # Fleet-wide, like the sibling waypoints.* registry drills:
           # waypoint_detail() has no consignor filter, and _event_run only
           # enforces per-record tenancy for subject="trip". Without this a
           # scoped caller would read every tenant's trips at that waypoint.
           scoped_available=False,
           dataset="wp_visits", columns=WP_VISIT_COLS,
           row_link="/trips/{i_trip_no}", sort="stopped_min", order="desc",
           all_label="Every vehicle seen at this waypoint, longest stop first",
           definition="Per-trip visits recorded at this waypoint."),

    _event("detained", "Detained Here", subject="waypoint", surface="network",
           # Fleet-wide, like the sibling waypoints.* registry drills:
           # waypoint_detail() has no consignor filter, and _event_run only
           # enforces per-record tenancy for subject="trip". Without this a
           # scoped caller would read every tenant's trips at that waypoint.
           scoped_available=False,
           dataset="wp_visits", columns=WP_VISIT_COLS,
           row_link="/trips/{i_trip_no}", event_filter=_detained,
           sort="stopped_min", order="desc",
           exception_label="Vehicles that stood still here",
           all_label="Every vehicle seen at this waypoint",
           definition="Visits where the vehicle recorded standstill time."),

    _event("rolled_through", "Rolled Through", subject="waypoint", surface="network",
           # Fleet-wide, like the sibling waypoints.* registry drills:
           # waypoint_detail() has no consignor filter, and _event_run only
           # enforces per-record tenancy for subject="trip". Without this a
           # scoped caller would read every tenant's trips at that waypoint.
           scoped_available=False,
           dataset="wp_visits", columns=WP_VISIT_COLS,
           row_link="/trips/{i_trip_no}", event_filter=_rolled_through,
           sort="first_ping", order="desc",
           exception_label="Vehicles that passed without stopping",
           all_label="Every vehicle seen at this waypoint",
           definition="Visits with no recorded standstill."),

    # ── Hotspots board — the ranked investigation queue ─────────────────
    _hotspot("clusters", "Hotspots Found",
             sort="d_score", order="desc",
             definition="COUNT(*) of every cluster; the ranked queue hides "
                        "low-support and amenity-adjacent ones (matched)."),

    _hotspot("stops", "Stops Clustered",
             sort="i_stops", order="desc",
             definition="SUM(stops) across every cluster, queued or not."),

    _hotspot("top_score", "Top Score",
             sort="d_score", order="desc",
             definition="MAX(score) across every cluster."),

    _hotspot("corpus_stops", "Stop Corpus",
             sort="i_stops", order="desc",
             definition="Total stop events extracted into the corpus. The drill "
                        "shows the clusters those stops were grouped into."),

    # ── GPS Network board — gps_waypoint_agg (consignor-scoped) ─────────
    # Raw-volume KPIs (pings) drill to the per-waypoint aggregate, never to
    # individual pings — there are millions, and the aggregate is the answer.
    _network("pings", "GPS Pings",
             sort="pings", order="desc",
             all_label="Waypoints by GPS ping volume",
             definition="SUM(pings) across the tracked network."),

    _network("waypoints", "Waypoints Seen",
             sort="stopped_hours", order="desc",
             all_label="Waypoints by accumulated standstill",
             definition="COUNT(DISTINCT waypoint) in the GPS network."),

    _network("states", "States Covered", group_by="state",
             columns=[_c("state", "State"), _c("waypoints", "Waypoints", "right", "int"),
                      _c("trips", "Trips", "right", "int"),
                      _c("vehicles", "Vehicles", "right", "int"),
                      _c("stopped_hours", "Standstill (h)", "right", "hours")],
             sort="stopped_hours", order="desc",
             all_label="States by network footprint",
             definition="COUNT(DISTINCT state)."),

    _network("trips", "Trips Tracked",
             sort="trips", order="desc",
             all_label="Waypoints by trips passing through",
             definition="Trips with GPS coverage in the network."),

    _network("vehicles", "Vehicles",
             sort="vehicles", order="desc",
             all_label="Waypoints by distinct vehicles seen",
             definition="Distinct vehicles seen in the GPS network."),

    # ── Waypoint Analysis board — the registry summarises itself ────────
    # `row_type: aggregate`: these KPIs count waypoints, not trips, so a drill
    # lists waypoints. `scoped_available=False` because the registry is
    # fleet-wide with no consignor dimension (api/tta.py:437-447).
    _registry("waypoints", "Waypoints Registered",
              sort="stopped_min", order="desc",
              all_label="Every registered waypoint, biggest time sink first",
              definition="COUNT(DISTINCT waypoint)."),

    _registry("total_stop_events", "Stop Events Stored",
              extra=[_c("stop_events", "Stop events", "right", "int")],
              sql_denominator=("s.stop_events > 0", []),
              sort="stop_events", order="desc",
              all_label="Waypoints with the most stop events",
              definition="SUM(stop_events) across the registry."),

    _registry("total_stopped_min", "Total Standstill",
              sort="stopped_min", order="desc",
              all_label="Waypoints by accumulated standstill",
              definition="SUM(stopped_min) across the registry."),

    _registry("longest_stop_min", "Longest Single Stop",
              extra=[_c("longest_stop_min", "Longest stop", "right", "int")],
              sql_denominator=("s.longest_stop_min IS NOT NULL", []),
              sort="longest_stop_min", order="desc",
              all_label="Waypoints by their longest recorded stop",
              definition="MAX(longest_stop_min) across the registry."),

    _registry("worst_waypoint", "Worst Waypoint",
              sort="stopped_min", order="desc",
              all_label="Waypoints ranked by accumulated standstill",
              definition="The waypoint with MAX(stopped_min)."),

    # ── Trips list board (/trips) — GET /trips/stats ────────────────────
    # A third population again: that endpoint counts only trips with both a
    # start and an arrival, which is neither the raw table nor the summary set.
    _triplist("total_trips", "Total Trips",
              extra=[_c("trip_status", "Status")],
              sql_count_distinct=_TRIP_KEY,
              sort="trip_start", order="desc",
              all_label="Trips with a recorded start and arrival (each drop listed)",
              definition="COUNT(DISTINCT trip) WHERE trip_start IS NOT NULL AND ata_in IS NOT NULL."),

    _triplist("total_deliveries", "Deliveries",
              extra=[_c("trip_status", "Status")],
              sort="trip_start", order="desc",
              all_label="Deliveries with a recorded start and arrival",
              definition="COUNT(*) WHERE trip_start IS NOT NULL AND ata_in IS NOT NULL — one per drop."),

    _triplist("completed_trips", "Completed Trips",
              extra=[_c("trip_status", "Status")],
              sql_mask=("t.trip_status IN ('C', 'Close')", []),
              sort="trip_start", order="desc",
              exception_label="Completed trips",
              definition="COUNT(trip_status IN ('C','Close')) — the feed writes 'Close'."),

    _triplist("active_trips", "Active Trips",
              extra=[_c("trip_status", "Status")],
              sql_mask=("(t.trip_status NOT IN ('C', 'Close') OR t.trip_status IS NULL)", []),
              sort="trip_start", order="desc",
              exception_label="Trips still running",
              definition="COUNT(trip_status NOT IN ('C','Close') OR NULL)."),

    _triplist("avg_duration_minutes", "Avg Duration",
              extra=[_c("trip_duration_minutes", "Duration (min)", "right", "int")],
              sort="trip_duration_minutes", order="desc",
              all_label="Longest trips first",
              definition="AVG(TIMESTAMPDIFF(MINUTE, trip_start, ata_in))."),

    _triplist("avg_speed_kmph", "Avg Speed",
              extra=[_c("avg_speed_kmph", "Avg speed", "right", "number"),
                     _c("trip_km", "Distance", "right", "km")],
              sql_denominator=("t.avg_speed_kmph IS NOT NULL", []),
              sort="avg_speed_kmph", order="desc",
              all_label="Fastest trips first",
              definition="AVG(avg_speed_kmph)."),

    _triplist("eta_success_rate", "ETA Success Rate",
              extra=[_c("eta_met", "ETA met", "right", "bool"),
                     _c("eta_delay_minutes", "Delay (min)", "right", "int")],
              sql_denominator=("t.eta_met IS NOT NULL", []),
              sql_mask=("t.eta_met = 0", []),
              sort="eta_delay_minutes", order="desc",
              exception_label="Trips that missed their ETA",
              all_label="All trips with an ETA outcome",
              definition="SUM(eta_met = 1) / COUNT(eta_met) x 100."),

    # ── Entity roll-ups over the analytics frame ────────────────────────
    # Counts shown on carrier/partner pages that `_kpi_block` does not itself
    # emit, so they live on their own surface rather than as analytics.* orphans.
    DrillSpec(key="group.drivers", title="Drivers", surface="analytics",
              source="tta", row_type="entity", group_by="driver_name",
              columns=[_c("name", "Driver"), _c("trips", "Trips", "right", "int"),
                       _c("otd_pct", "OTD %", "right", "percent"),
                       _c("total_km", "Distance", "right", "km"),
                       _c("speed_violations", "Violations", "right", "int")],
              sort="trips", order="desc",
              all_label="Drivers in this window, busiest first",
              definition="COUNT(DISTINCT driver_name)."),

    DrillSpec(key="group.consignors", title="Consignors", surface="analytics",
              source="tta", row_type="entity", group_by="consignor",
              columns=[_c("name", "Consignor"), _c("trips", "Trips", "right", "int"),
                       _c("otd_pct", "OTD %", "right", "percent"),
                       _c("destinations", "Destinations", "right", "int"),
                       _c("total_km", "Distance", "right", "km")],
              sort="trips", order="desc",
              all_label="Consignors in this window, busiest first",
              definition="COUNT(DISTINCT consignor)."),

    DrillSpec(key="group.consignees", title="Customers", surface="analytics",
              source="tta", row_type="entity", group_by="consignee",
              columns=[_c("name", "Customer"), _c("trips", "Trips", "right", "int"),
                       _c("otd_pct", "OTD %", "right", "percent"),
                       _c("avg_transit_hours", "Avg transit", "right", "hours"),
                       _c("total_km", "Distance", "right", "km")],
              sort="trips", order="desc",
              all_label="Customers in this window, busiest first",
              definition="COUNT(DISTINCT consignee)."),

    # ── Entity detail pages (driver / vehicle / route) ──────────────────
    # Backed by the `*_summary` tables, so every spec carries SUMMARY_BASE.
    _entity("total_trips", "Total Trips",
            extra=[_c("trip_status", "Status")],
            sql_count_distinct=_TRIP_KEY,
            sort="trip_start", order="desc",
            all_label="Trips for this entity (each drop listed)",
            definition="COUNT(DISTINCT trip) over the summary population."),

    _entity("total_deliveries", "Deliveries",
            extra=[_c("trip_status", "Status")],
            sort="trip_start", order="desc",
            all_label="Deliveries for this entity",
            definition="COUNT(*) over the summary population — one per drop."),

    _entity("eta_success_rate", "ETA Success Rate",
            extra=[_c("eta_met", "ETA met", "right", "bool"),
                   _c("eta_delay_minutes", "Delay (min)", "right", "int")],
            sql_denominator=("t.eta_met IS NOT NULL", []),
            sql_mask=("t.eta_met = 0", []),
            sort="eta_delay_minutes", order="desc",
            exception_label="Trips that missed their ETA",
            all_label="All trips with an ETA outcome",
            definition="SUM(eta_met = 1) / COUNT(eta_met) x 100."),

    _entity("avg_eta_delay_min", "Avg ETA Delay",
            extra=[_c("eta_delay_minutes", "Delay (min)", "right", "int"),
                   _c("eta_met", "ETA met", "right", "bool")],
            sql_denominator=("t.eta_delay_minutes IS NOT NULL", []),
            sort="eta_delay_minutes", order="desc",
            all_label="Worst delays first",
            definition="AVG(eta_delay_minutes)."),

    _entity("avg_duration_min", "Avg Duration",
            extra=[_c("trip_duration_minutes", "Duration (min)", "right", "int")],
            sort="trip_duration_minutes", order="desc",
            all_label="Longest trips first",
            definition="AVG(trip_duration_minutes)."),

    _entity("avg_speed_kmph", "Avg Speed",
            extra=[_c("avg_speed_kmph", "Avg speed", "right", "number"),
                   _c("trip_km", "Distance", "right", "km")],
            sql_denominator=("t.avg_speed_kmph IS NOT NULL", []),
            sort="avg_speed_kmph", order="desc",
            all_label="Fastest trips first",
            definition="AVG(avg_speed_kmph)."),

    _entity("total_distance_km", "Total Distance",
            extra=[_c("trip_km", "Distance", "right", "km")],
            sql_denominator=("t.trip_km IS NOT NULL", []),
            sort="trip_km", order="desc",
            all_label="Longest hauls first",
            definition="SUM(trip_km)."),

    _entity("avg_distance_km", "Avg Distance",
            extra=[_c("trip_km", "Distance", "right", "km")],
            sql_denominator=("t.trip_km IS NOT NULL", []),
            sort="trip_km", order="desc",
            all_label="Longest hauls first",
            definition="AVG(trip_km)."),

    _entity("vehicles_used", "Vehicles Used", row_type="entity",
            group_by="vehicle",
            columns=[_c("asset_id", "Vehicle"), _c("asset_type", "Type"),
                     _c("total_trips", "Trips", "right", "int"),
                     _c("total_distance_km", "Distance", "right", "km"),
                     _c("avg_speed_kmph", "Avg speed", "right", "number")],
            row_link="/vehicles/{vehicle_id}", sort="total_trips", order="desc",
            all_label="Vehicles this entity used, most trips first",
            definition="COUNT(DISTINCT vehicle_id)."),

    _entity("drivers_used", "Drivers Used", row_type="entity",
            group_by="driver",
            columns=[_c("driver_name", "Driver"), _c("driver_mobile", "Mobile"),
                     _c("total_trips", "Trips", "right", "int"),
                     _c("eta_success_rate", "ETA %", "right", "percent"),
                     _c("total_distance_km", "Distance", "right", "km")],
            row_link="/drivers/{driver_id}", sort="total_trips", order="desc",
            all_label="Drivers who ran this vehicle, most trips first",
            definition="COUNT(DISTINCT driver_id)."),

    # ── Trips board · tta_trips SQL — /tta/trips computes its own KPI block ──
    # Same trips as the analytics surface, but its own filter model (free-text
    # `search` + `status`) and its own definitions, so it gets its own specs.
    _trips("total_trips", "Total Trips", sort="dt_trip_start", order="desc",
           all_label="Trips matching the current search and status",
           definition="COUNT(*) over tta_trips matching search/status."),

    _trips("closed_trips", "Closed Trips",
           extra=[_c("c_trip_status", "Status")],
           sql_mask=("LOWER(t.c_trip_status) LIKE '%%close%%'", []),
           sort="dt_trip_start", order="desc",
           exception_label="Closed trips",
           definition="COUNT(trip_status LIKE '%close%')."),

    _trips("active_trips", "Active Trips",
           extra=[_c("c_trip_status", "Status")],
           sql_mask=("LOWER(COALESCE(t.c_trip_status, '')) NOT LIKE '%%close%%'", []),
           sort="dt_trip_start", order="desc",
           exception_label="Trips still running",
           definition="COUNT(trip_status NOT LIKE '%close%')."),

    _trips("total_deliveries", "Deliveries", sql_grain="delivery",
           sort="dt_trip_start", order="desc",
           all_label="Deliveries (eTrans records) matching the current search and status",
           definition="COUNT(*) over eTrans records — one per delivery, so a two-drop "
                      "trip counts twice."),

    _trips("ontime_pct", "On-Time %", sql_grain="delivery",
           extra=[_c("i_delivery_delta_min", "Delay (min)", "right", "int"),
                  _c("c_trip_status", "Status")],
           # SUM(...)/SUM(delta IS NOT NULL): the base is trips with a recorded
           # delta, and "late" is a strictly positive delta.
           sql_denominator=("m.i_delivery_delta_min IS NOT NULL", []),
           sql_mask=("m.i_delivery_delta_min > 0", []),
           sort="i_delivery_delta_min", order="desc",
           exception_label="Trips that arrived late",
           all_label="All trips with a recorded delivery delta",
           definition="SUM(delivery_delta_min <= 0) / COUNT(delivery_delta_min) x 100. "
                      "Note: the Analytics board's OTD prefers the provider's "
                      "delivery status text, so the two can differ slightly."),

    _trips("avg_transit_min", "Avg Transit", sql_grain="delivery",
           extra=[_c("i_transit_time_min", "Transit (min)", "right", "int")],
           sql_denominator=("m.i_transit_time_min IS NOT NULL AND NOT "
                            "(m.dt_trip_ata IS NULL AND m.i_transit_time_min = 0)", []),
           sort="i_transit_time_min", order="desc",
           all_label="Slowest journeys first",
           definition="AVG(transit_time_min), excluding trips that never arrived "
                      "(the feed sends 00:00 for those, which is unknown, not zero)."),

    _trips("avg_detention_min", "Avg Detention", sql_grain="delivery",
           extra=[_c("i_detention_min", "Detention (min)", "right", "int")],
           sql_denominator=("m.i_detention_min IS NOT NULL AND NOT "
                            "(m.dt_ata_out IS NULL AND m.i_detention_min = 0)", []),
           sort="i_detention_min", order="desc",
           all_label="Longest detentions first",
           definition="AVG(detention_min), excluding trips with no release time "
                      "(00:00 there means unknown, not zero)."),

    _trips("total_distance_km", "Total Distance", sql_grain="delivery",
           extra=[_c("d_distance_travelled_km", "Distance", "right", "km")],
           sql_denominator=("m.d_distance_travelled_km IS NOT NULL", []),
           sort="d_distance_travelled_km", order="desc",
           all_label="Longest hauls first",
           definition="SUM(distance_travelled_km)."),

    _trips("gps_coverage_pct", "GPS Tracked (last count)",
           # stored count: set when GPS loads and by the scheduled refresh; a
           # retention purge leaves it stale until the next refresh
           extra=[_c("i_gps_ping_count", "GPS pings (last count)", "right", "int")],
           sql_mask=("t.i_gps_ping_count = 0", []),
           sort="i_gps_ping_count", order="asc",
           exception_label="Trips with no GPS pings at all",
           all_label="All trips, least tracked first",
           definition="COUNT(gps_ping_count > 0) / COUNT(*) x 100. The ping count is "
                      "stored per trip when GPS loads and recounted by the scheduled "
                      "refresh; trips whose pings were purged keep counting until the "
                      "next refresh."),

    _fleet("total_vehicles", "Active Vehicles", row_type="entity",
           group_by="vehicle",
           columns=[_c("asset_id", "Vehicle"), _c("asset_type", "Type"),
                    _c("total_trips", "Trips", "right", "int"),
                    _c("total_distance_km", "Distance", "right", "km"),
                    _c("avg_speed_kmph", "Avg speed", "right", "number")],
           row_link="/vehicles/{vehicle_id}", sort="total_trips", order="desc",
           all_label="Vehicles with a trip in range, busiest first",
           definition="COUNT(DISTINCT vehicle_id) with at least one trip in range."),
]

# ----------------------------------------------------------------------
# Geofence metrics (tta_trip_fence_metrics)
# ----------------------------------------------------------------------
# Its own surface rather than more `analytics.*` keys, because the population is
# different and saying so matters. A fence metric exists only for a trip whose
# node has an authored fence AND whose GPS survived the retention window, which
# today is ~1% of trips. Mixed into the analytics board those tiles would read
# as fleet facts; here the denominator is visible in the drawer.
FENCE_BASE = [
    _c("i_trip_no", "Trip"),
    _c("dt_trip_start", "Departed", type_="datetime"),
    _c("s_trans_name", "Transporter"),
    _c("s_org_node_name", "Origin"),
    _c("s_dest_node_name", "Destination"),
    _c("s_asset_id", "Vehicle"),
]
FENCE_LINK = "/trips/{i_trip_no}"

# Only trips derivation actually resolved. 'no_fence' and 'no_gps' rows exist so
# the purge guard can tell "considered" from "not considered" -- they are not
# measurements and must never reach a denominator. Mirrors
# geofence.FENCE_BASE_SQL, which is what the KPI block itself runs over.
FENCE_BASE_POP = ("fm.s_status IN ('ok', 'partial')", [])

# 4 h, the same free-time benchmark geofence.ORIGIN_FREE_TIME_MIN and
# tta_plant_delay.DEFAULT_BENCHMARK_MIN use.
_FREE_TIME_MIN = 240


def _fence(key, title, *, extra=None, **kw) -> DrillSpec:
    """Geofence-metric spec over tta_trip_fence_metrics joined to tta_trips."""
    cols = FENCE_BASE + list(extra or [])
    kw.setdefault("row_link", FENCE_LINK)
    kw.setdefault("filters", ["date_from", "date_to"])
    kw.setdefault("sql_base", FENCE_BASE_POP)
    return DrillSpec(key=f"fence.{key}", title=title, surface="geofence",
                     source="fence", row_type="trip", columns=cols, **kw)


_FENCE_SPECS = [
    _fence("origin_detention_avg_min", "Avg origin detention",
           extra=[_c("i_origin_detention_min", "Origin detention (min)", "right", "int")],
           sql_denominator=("fm.i_origin_detention_min IS NOT NULL", []),
           sql_mask=("fm.i_origin_detention_min > %s", [_FREE_TIME_MIN]),
           sort="i_origin_detention_min", order="desc",
           exception_label="Over free time", all_label="All measured trips",
           definition=("AVG(first confirmed exit from the origin geofence at/after "
                       "dt_trip_start, minus dt_trip_start). Zero means the truck was "
                       "already outside the fence when it was released; NULL means it "
                       "was never observed leaving.")),
    _fence("origin_detention_rate_pct", "Origin detention rate",
           extra=[_c("i_origin_detention_min", "Origin detention (min)", "right", "int")],
           sql_denominator=("fm.i_origin_detention_min IS NOT NULL", []),
           sql_mask=("fm.i_origin_detention_min > %s", [_FREE_TIME_MIN]),
           sort="i_origin_detention_min", order="desc",
           exception_label="Over free time", all_label="All measured trips",
           definition="Share of measured trips whose origin detention exceeds the 4 h free time."),
    _fence("origin_reentry_rate_pct", "Origin re-entry rate",
           extra=[_c("i_origin_reentries", "Re-entries", "right", "int")],
           sql_mask=("fm.i_origin_reentries > 0", []),
           sort="i_origin_reentries", order="desc",
           exception_label="Returned to the plant", all_label="All measured trips",
           definition=("Share of trips that left the origin geofence and came back -- "
                       "rejected loads, weighbridge returns, gate turn-backs.")),
    _fence("dest_arrival_lag_avg_min", "Avg destination arrival lag",
           extra=[_c("i_dest_arrival_lag_min", "Arrival lag (min)", "right", "int")],
           sql_denominator=("fm.i_dest_arrival_lag_min IS NOT NULL", []),
           sql_mask=("fm.i_dest_arrival_lag_min > 60", []),
           sort="i_dest_arrival_lag_min", order="desc",
           exception_label="Arrived over an hour before the stamp",
           all_label="All measured trips",
           definition=("AVG(dt_trip_ata minus the confirmed destination fence entry). "
                       "How long the truck was physically at the consignee before the "
                       "arrival was stamped -- gate queue plus stamp lateness, neither "
                       "of which the declared detention can see.")),
    _fence("dest_dwell_avg_min", "Avg true destination detention",
           extra=[_c("i_dest_dwell_min", "True dwell (min)", "right", "int"),
                  _c("i_detention_min", "Declared detention (min)", "right", "int")],
           sql_denominator=("fm.i_dest_dwell_min IS NOT NULL", []),
           sql_mask=("fm.i_dest_dwell_min > %s", [_FREE_TIME_MIN]),
           sort="i_dest_dwell_min", order="desc",
           exception_label="Over 4 h on site", all_label="All measured trips",
           definition=("Fence entry to fence exit at the destination. The declared "
                       "i_detention_min starts at dt_trip_ata, so it cannot see the "
                       "queue before the arrival was stamped.")),
    _fence("line_haul_avg_min", "Avg true line-haul time",
           extra=[_c("i_line_haul_min", "Line-haul (min)", "right", "int"),
                  _c("i_transit_time_min", "Declared transit (min)", "right", "int")],
           sql_denominator=("fm.i_line_haul_min IS NOT NULL", []),
           sql_mask=("m.i_transit_time_min > 0 AND fm.i_line_haul_min < m.i_transit_time_min * 0.8", []),
           sort="i_line_haul_min", order="desc",
           exception_label="Declared transit inflated over 20% by facility time",
           all_label="All measured trips",
           definition=("Origin fence exit to destination fence entry -- transit with the "
                       "facility time at BOTH ends removed. The declared transit "
                       "(dt_trip_start to dt_trip_ata) contains plant and consignee time, "
                       "which is why it cannot fairly compare lanes or carriers.")),
    _fence("start_drift_avg_min", "Gate-out stamp drift",
           extra=[_c("i_start_drift_min", "Drift (min)", "right", "int")],
           sql_denominator=("fm.i_start_drift_min IS NOT NULL", []),
           sql_mask=("ABS(fm.i_start_drift_min) > 60", []),
           sort="i_start_drift_min", order="desc",
           exception_label="Stamp off by over an hour", all_label="All measured trips",
           definition=("dt_trip_start minus the confirmed fence crossing nearest to it. "
                       "Positive = the gate-out stamp was written AFTER the truck had "
                       "already gone. A data-quality reading: it says which stamps can "
                       "be trusted.")),
]

_SPECS += _FENCE_SPECS

CATALOG: dict[str, DrillSpec] = {s.key: s for s in _SPECS}


# ----------------------------------------------------------------------
# Lookup
# ----------------------------------------------------------------------

def resolve_key(key: str) -> Optional[DrillSpec]:
    """Find a spec by its canonical `surface.field` key, or by a bare field name
    when that name is unambiguous — so both `/drilldown/analytics.otd_pct` and
    `/drilldown/otd_pct` work, while an ambiguous bare key (`avg_speed_kmph`,
    which exists on two surfaces) resolves to nothing and 404s with a hint."""
    if not key:
        return None
    if key in CATALOG:
        return CATALOG[key]
    matches = [s for s in _SPECS if s.key.split(".", 1)[1] == key]
    return matches[0] if len(matches) == 1 else None


def ambiguous(key: str) -> list[str]:
    """Canonical keys a bare name could have meant — for a helpful 404."""
    return [s.key for s in _SPECS if s.key.split(".", 1)[1] == key]


def spec_payload(spec: DrillSpec) -> dict:
    """Serialise a spec for the catalog endpoint (masks are not public)."""
    return {
        "key": spec.key,
        "title": spec.title,
        "surface": spec.surface,
        "source": spec.source,
        "row_type": spec.row_type,
        "served": spec.served,
        "default_mode": "exceptions" if spec.has_exceptions else "all",
        "exception_label": spec.exception_label,
        "all_label": spec.all_label,
        "sort": spec.sort,
        "order": spec.order,
        "filters": list(spec.filters),
        "columns": list(spec.columns),
        "row_link": spec.row_link,
        "scoped_available": spec.scoped_available,
        "definition": spec.definition,
    }


def catalog_payload(surface: str = "", source: str = "") -> list[dict]:
    out = [s for s in _SPECS
           if (not surface or s.surface == surface) and (not source or s.source == source)]
    return [spec_payload(s) for s in out]
