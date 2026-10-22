"""
Smart-Truck Backend MCP server
------------------------------
Exposes the Smart-Truck REST API (FastAPI, also documented at /docs) as MCP tools
so an MCP-client chatbot can query the whole platform: fleet dashboard, drivers,
vehicles, trips, routes, the TTA trip/GPS suite, the TTA analytics dashboard,
consignors/consignees, locations and TMS-sync status.

Design notes
  * Read/query endpoints are exposed as tools; date-filtered dashboard endpoints
    thread date_from/date_to through so the chatbot can ask "…in the last week".
  * Consignor (tenant) scoping: pass `consignor_id` (the entity id, = cnr_id) on
    any data tool to restrict the whole response to that one consignor — there is
    no cross-consignor bleed. `consignor_id=0` (the default) means "all
    consignors" (rollup). The id is forwarded verbatim to the backend, which
    enforces the filter; the MCP layer adds no scoping logic of its own.
    Roster/rollup tools (list_consignors, consignors_overview) and global
    admin/sync tools are intentionally NOT consignor-scoped.
  * Destructive/admin operations (upload, purge, backup, settings writes) are
    intentionally NOT exposed — a chatbot should never trigger them. The only
    write kept is the idempotent summary refresh.
  * Every path mirrors the FastAPI route 1:1; BACKEND_URL points at /api/v1.
  * Feed: tools on trip data take `trip_scope` = "ZONAL" (default, long-haul) or
    "LOCAL" (in-plant feed); one feed per call, the backend refuses anything else.
"""
from fastmcp import FastMCP
import httpx
import os

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8090/api/v1")  # API_PORT in .env

mcp = FastMCP("SmartTruckBackend")


async def _get(path: str, params: dict | None = None) -> dict | list:
    """GET request to the backend API (drops None/empty params)."""
    clean = {k: v for k, v in (params or {}).items() if v not in (None, "", 0) or k in ("limit", "page")}
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.get(f"{BACKEND_URL}{path}", params=clean)
        r.raise_for_status()
        return r.json()


def _scope(consignor_id: int = 0, **extra) -> dict:
    """Merge the consignor (entity) scope into a params dict.

    consignor_id=0 -> unscoped (all consignors). Any other id -> that consignor
    only. _get() drops the 0 so unscoped requests send no consignor_id param.
    """
    return {"consignor_id": consignor_id, **extra}


def _dash_filters(consignor_id: int = 0, date_from: str = "", date_to: str = "", transporters: str = "",
                  destinations: str = "", vehicle_categories: str = "", own_market: str = "",
                  consignors: str = "", consignees: str = "", vehicles: str = "", drivers: str = "",
                  device_types: str = "", asset_makes: str = "") -> dict:
    """Shared TTA-dashboard filter params (multi-values are ||-separated).

    `consignor_id` is the authoritative tenant scope (by id); the free-text
    `consignors` filter is ignored by the backend while a consignor_id is set.
    consignees/vehicles/drivers/device_types/asset_makes are additional exact-
    match list filters (customer name / vehicle no / driver / device / make).
    NOTE: there is no ship-to-party-code filter — that field is not in the feed.
    """
    return {
        "consignor_id": consignor_id,
        "date_from": date_from, "date_to": date_to, "transporters": transporters,
        "destinations": destinations, "vehicle_categories": vehicle_categories,
        "own_market": own_market, "consignors": consignors,
        "consignees": consignees, "vehicles": vehicles, "drivers": drivers,
        "device_types": device_types, "asset_makes": asset_makes,
    }


# ── Fleet Dashboard ───────────────────────────────────────────────────────────

@mcp.tool()
async def get_fleet_summary(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Fleet summary: total trips, drivers, vehicles, distance, avg speed, ETA
    success rate. `consignor_id` scopes to one consignor (0 = all). Optional
    date_from/date_to (YYYY-MM-DD) restrict to that window."""
    return await _get("/dashboard/summary", {**(_scope(consignor_id, date_from=date_from, date_to=date_to)), "trip_scope": trip_scope})


@mcp.tool()
async def get_daily_trend(consignor_id: int = 0, days: int = 30, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Daily fleet stats for one consignor (or all). With date_from/date_to → that span; else the last `days` days."""
    return await _get("/dashboard/daily-trend", {**(_scope(consignor_id, days=days, date_from=date_from, date_to=date_to)), "trip_scope": trip_scope})


@mcp.tool()
async def get_top_drivers(consignor_id: int = 0, limit: int = 10, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Top drivers by trips for one consignor (or all). A date range recomputes live from trips in that window."""
    return await _get("/dashboard/top-drivers", {**(_scope(consignor_id, limit=limit, date_from=date_from, date_to=date_to)), "trip_scope": trip_scope})


@mcp.tool()
async def get_route_heatmap(consignor_id: int = 0, limit: int = 20, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Busiest origin→destination pairs for one consignor (or all), optionally within a date window."""
    return await _get("/dashboard/route-heatmap", {**(_scope(consignor_id, limit=limit, date_from=date_from, date_to=date_to)), "trip_scope": trip_scope})


@mcp.tool()
async def get_active_drivers(consignor_id: int = 0, date_from: str = "", date_to: str = "", limit: int = 200, trip_scope: str = "") -> dict:
    """Drivers with ≥1 trip in the window (scoped to one consignor or all) — the 'Active Drivers' KPI list."""
    return await _get("/dashboard/active-drivers", {**(_scope(consignor_id, date_from=date_from, date_to=date_to, limit=limit)), "trip_scope": trip_scope})


@mcp.tool()
async def get_active_vehicles(consignor_id: int = 0, date_from: str = "", date_to: str = "", limit: int = 200, trip_scope: str = "") -> dict:
    """Vehicles with ≥1 trip in the window (scoped to one consignor or all) — the 'Vehicles' KPI list."""
    return await _get("/dashboard/active-vehicles", {**(_scope(consignor_id, date_from=date_from, date_to=date_to, limit=limit)), "trip_scope": trip_scope})


@mcp.tool()
async def get_recent_trips(consignor_id: int = 0, date_from: str = "", date_to: str = "", limit: int = 200, trip_scope: str = "") -> dict:
    """Trips in the window (scoped to one consignor or all) — the 'Total Trips' KPI drill-down."""
    return await _get("/dashboard/recent-trips", {**(_scope(consignor_id, date_from=date_from, date_to=date_to, limit=limit)), "trip_scope": trip_scope})


@mcp.tool()
async def get_recent_alerts(consignor_id: int = 0, limit: int = 20, trip_scope: str = "") -> dict:
    """Recent fleet alerts (anomalies, delays, issues). Scoped to one consignor's trip-linked alerts when consignor_id is set."""
    return await _get("/dashboard/alerts/recent", {**(_scope(consignor_id, limit=limit)), "trip_scope": trip_scope})


# ── Drivers ──────────────────────────────────────────────────────────────────

@mcp.tool()
async def list_drivers(consignor_id: int = 0, page: int = 1, limit: int = 20, search: str = "",
                       sort_by: str = "total_trips", sort_order: str = "desc", trip_scope: str = "") -> dict:
    """List drivers with pagination, scoped to one consignor (or all). Search by name. Sort by total_trips, eta_success_rate, avg_speed_kmh."""
    return await _get("/drivers", {**(_scope(consignor_id, page=page, limit=limit, sort_by=sort_by, sort_order=sort_order, search=search)), "trip_scope": trip_scope})


@mcp.tool()
async def get_driver_detail(driver_id: int, consignor_id: int = 0, trip_scope: str = "") -> dict:
    """Detailed driver profile (scoped to one consignor's trips when set): summary stats, recent trips, vehicles used, frequent routes."""
    return await _get(f"/drivers/{driver_id}", {**(_scope(consignor_id)), "trip_scope": trip_scope})


@mcp.tool()
async def get_driver_trips(driver_id: int, consignor_id: int = 0, page: int = 1, limit: int = 20, trip_scope: str = "") -> dict:
    """Paginated trips for a specific driver, scoped to one consignor (or all)."""
    return await _get(f"/drivers/{driver_id}/trips", {**(_scope(consignor_id, page=page, limit=limit)), "trip_scope": trip_scope})


@mcp.tool()
async def get_driver_trend(driver_id: int, consignor_id: int = 0, group_by: str = "month",
                           date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Driver performance trend over time (scoped to one consignor or all). group_by: month, week, or day."""
    return await _get(f"/drivers/{driver_id}/trend", {**(_scope(consignor_id, group_by=group_by, date_from=date_from, date_to=date_to)), "trip_scope": trip_scope})


@mcp.tool()
async def get_driver_driving_pattern(driver_id: int, consignor_id: int = 0, trip_scope: str = "") -> dict:
    """Driver waypoint-based driving patterns (scoped to one consignor or all): hourly activity, speed distribution, daily patterns."""
    return await _get(f"/drivers/{driver_id}/driving-pattern", {**(_scope(consignor_id)), "trip_scope": trip_scope})


# ── Vehicles ─────────────────────────────────────────────────────────────────

@mcp.tool()
async def list_vehicles(consignor_id: int = 0, page: int = 1, limit: int = 20, search: str = "",
                        sort_by: str = "total_trips", sort_order: str = "desc", trip_scope: str = "") -> dict:
    """List vehicles with pagination, scoped to one consignor (or all). Search by asset ID. Sort by total_trips, total_distance_km."""
    return await _get("/vehicles", {**(_scope(consignor_id, page=page, limit=limit, sort_by=sort_by, sort_order=sort_order, search=search)), "trip_scope": trip_scope})


@mcp.tool()
async def get_vehicle_detail(vehicle_id: int, consignor_id: int = 0, trip_scope: str = "") -> dict:
    """Vehicle details (scoped to one consignor's trips when set): summary stats, drivers who used it, recent trips."""
    return await _get(f"/vehicles/{vehicle_id}", {**(_scope(consignor_id)), "trip_scope": trip_scope})


@mcp.tool()
async def get_vehicle_trips(vehicle_id: int, consignor_id: int = 0, page: int = 1, limit: int = 20, trip_scope: str = "") -> dict:
    """Paginated trips for a specific vehicle, scoped to one consignor (or all)."""
    return await _get(f"/vehicles/{vehicle_id}/trips", {**(_scope(consignor_id, page=page, limit=limit)), "trip_scope": trip_scope})


# ── Trips (legacy fact table) ────────────────────────────────────────────────

@mcp.tool()
async def list_trips(
    consignor_id: int = 0,
    page: int = 1, limit: int = 20,
    driver_id: int = 0, vehicle_id: int = 0,
    origin: str = "", destination: str = "",
    trip_status: str = "", eta_met: str = "",
    date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """List trips scoped to one consignor (or all), with filters: driver_id, vehicle_id, origin, destination, trip_status, eta_met (yes/no), date range."""
    params = _scope(consignor_id, page=page, limit=limit, origin=origin, destination=destination,
                    trip_status=trip_status, eta_met=eta_met, date_from=date_from, date_to=date_to)
    if driver_id:
        params["driver_id"] = driver_id
    if vehicle_id:
        params["vehicle_id"] = vehicle_id
    return await _get("/trips", {**(params), "trip_scope": trip_scope})


@mcp.tool()
async def get_trip_stats(consignor_id: int = 0, trip_scope: str = "") -> dict:
    """Trip statistics (scoped to one consignor or all): total, completed, active, avg duration, avg speed, ETA success rate."""
    return await _get("/trips/stats", {**(_scope(consignor_id)), "trip_scope": trip_scope})


@mcp.tool()
async def get_trip_detail(trip_id: int, consignor_id: int = 0) -> dict:
    """Full trip detail with waypoints, driver info, vehicle info, customer info. Returns not-found if the trip is outside consignor_id's scope."""
    return await _get(f"/trips/{trip_id}", _scope(consignor_id))


# ── Routes Analysis ──────────────────────────────────────────────────────────

@mcp.tool()
async def list_routes(consignor_id: int = 0, page: int = 1, limit: int = 20, search: str = "",
                      sort_by: str = "trip_count", sort_order: str = "desc", trip_scope: str = "") -> dict:
    """List routes (origin-destination pairs) with stats, scoped to one consignor (or all). Sort by trip_count, avg_duration_hours."""
    return await _get("/routes", {**(_scope(consignor_id, page=page, limit=limit, sort_by=sort_by, sort_order=sort_order, search=search)), "trip_scope": trip_scope})


@mcp.tool()
async def get_route_detail(origin: str, destination: str, consignor_id: int = 0, trip_scope: str = "") -> dict:
    """Detailed route analysis (scoped to one consignor or all): time patterns, top drivers, recent trips for an origin-destination pair."""
    return await _get("/routes/detail", {**(_scope(consignor_id, origin=origin, destination=destination)), "trip_scope": trip_scope})


# ── TTA Trips & GPS ──────────────────────────────────────────────────────────

@mcp.tool()
async def tta_status(consignor_id: int = 0) -> dict:
    """TTA ingestion status: row counts for tta_trips / metrics / GPS. Scoped to one consignor's rows when consignor_id is set."""
    return await _get("/tta/status", _scope(consignor_id))


@mcp.tool()
async def list_tta_trips(consignor_id: int = 0, page: int = 1, page_size: int = 25, search: str = "", status: str = "", trip_scope: str = "") -> dict:
    """List TTA trips (paginated), scoped to one consignor (or all). Search by trip no / vehicle / route; filter by status."""
    return await _get("/tta/trips", {**(_scope(consignor_id, page=page, page_size=page_size, search=search, status=status)), "trip_scope": trip_scope})


@mcp.tool()
async def get_tta_trip(trip_no: int, consignor_id: int = 0) -> dict:
    """Full TTA trip record: metrics, route, timings, device and GPS summary. Not-found if the trip is outside consignor_id's scope."""
    return await _get(f"/tta/trips/{trip_no}", _scope(consignor_id))


@mcp.tool()
async def get_tta_trip_analysis(trip_no: int, consignor_id: int = 0) -> dict:
    """Derived per-trip analysis (transit, detention, speed profile, milestones). Not-found if outside consignor_id's scope."""
    return await _get(f"/tta/trips/{trip_no}/analysis", _scope(consignor_id))


@mcp.tool()
async def get_tta_plant_delay(trip_no: int, consignor_id: int = 0, insights: bool = True,
                              radius_km: float = 25.0, benchmark_min: int = 240) -> dict:
    """GPS-reconstructed in-plant delay bundle for a trip (KPIs, station leaderboard, AI insight). Not-found if outside consignor_id's scope."""
    return await _get(f"/tta/trips/{trip_no}/plant-delay",
                      _scope(consignor_id, insights=insights, radius_km=radius_km, benchmark_min=benchmark_min))


@mcp.tool()
async def get_tta_trip_weather(trip_no: int, consignor_id: int = 0) -> dict:
    """Weather conditions reconstructed along a trip's GPS track. Not-found if outside consignor_id's scope."""
    return await _get(f"/tta/trips/{trip_no}/weather", _scope(consignor_id))


@mcp.tool()
async def get_tta_trip_gps(trip_no: int, consignor_id: int = 0, max_points: int = 2000) -> dict:
    """Raw GPS ping track for a trip (down-sampled to max_points). Not-found if outside consignor_id's scope."""
    return await _get(f"/tta/trips/{trip_no}/gps", _scope(consignor_id, max_points=max_points))


@mcp.tool()
async def compare_tta_trips(trips: str, consignor_id: int = 0) -> dict:
    """Side-by-side comparison of multiple TTA trips. `trips` = comma-separated trip numbers. All must belong to consignor_id when set."""
    return await _get("/tta/compare", _scope(consignor_id, trips=trips))


@mcp.tool()
async def list_waypoints(consignor_id: int = 0, page: int = 1, page_size: int = 25, search: str = "", sort: str = "stopped_min") -> dict:
    """Waypoint registry with accumulated standstill patterns. NOTE: the registry is a fleet-wide aggregate — unavailable when scoped to a
    single consignor_id (returns empty); use get_waypoint_analytics for consignor-scoped waypoint analytics."""
    return await _get("/tta/waypoints", _scope(consignor_id, page=page, page_size=page_size, search=search, sort=sort))


@mcp.tool()
async def get_waypoint(waypoint_id: int, consignor_id: int = 0) -> dict:
    """A single waypoint's full analysis pattern plus the per-trip visits behind it. Fleet-wide only — not-found when scoped to a consignor_id."""
    return await _get(f"/tta/waypoints/{waypoint_id}", _scope(consignor_id))


@mcp.tool()
async def get_waypoint_analytics(consignor_id: int = 0, limit: int = 20) -> dict:
    """Top waypoints by accumulated standstill (network-wide, or one consignor's trips when consignor_id is set)."""
    return await _get("/tta/analytics/waypoints", _scope(consignor_id, limit=limit))


@mcp.tool()
async def get_waypoint_heatmap(consignor_id: int = 0, mode: str = "stopped") -> dict:
    """Waypoint geo heatmap points (mode: stopped / trips / …). Scoped to one consignor's trips when consignor_id is set."""
    return await _get("/tta/analytics/heatmap", _scope(consignor_id, mode=mode))


@mcp.tool()
async def get_waypoint_hours(consignor_id: int = 0, top_n: int = 15) -> dict:
    """Standstill-by-hour profile for the top_n waypoints. Scoped to one consignor's trips when consignor_id is set."""
    return await _get("/tta/analytics/waypoint-hours", _scope(consignor_id, top_n=top_n))


@mcp.tool()
async def get_waypoint_states(consignor_id: int = 0) -> dict:
    """Waypoint counts / standstill aggregated by state. Scoped to one consignor's trips when consignor_id is set."""
    return await _get("/tta/analytics/states", _scope(consignor_id))


# ── TTA Analytics Dashboard (shared filters) ─────────────────────────────────

@mcp.tool()
async def tta_dashboard_meta(consignor_id: int = 0) -> dict:
    """Filter option lists (transporters/destinations/vehicles/consignors) + dataset date bounds. Scoped to one consignor when consignor_id is set."""
    return await _get("/tta/dashboard/meta", _scope(consignor_id))


@mcp.tool()
async def tta_dashboard_kpis(consignor_id: int = 0, date_from: str = "", date_to: str = "", transporters: str = "",
                             destinations: str = "", vehicle_categories: str = "",
                             own_market: str = "", consignors: str = "",
                             consignees: str = "", vehicles: str = "", drivers: str = "",
                             device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """TTA KPI block (trips, OTD, transit, detention, km, violations…) with previous-window deltas. Scoped to consignor_id when set."""
    return await _get("/tta/dashboard/kpis", {**(_dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)), "trip_scope": trip_scope})


@mcp.tool()
async def tta_dashboard_timeseries(consignor_id: int = 0, granularity: str = "D", date_from: str = "", date_to: str = "",
                                   transporters: str = "", destinations: str = "", vehicle_categories: str = "",
                                   own_market: str = "", consignors: str = "",
                              consignees: str = "", vehicles: str = "", drivers: str = "",
                              device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """Daily/weekly/monthly trend aggregates for one consignor (or all). granularity: D, W or M."""
    p = _dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)
    p["granularity"] = granularity
    return await _get("/tta/dashboard/timeseries", {**(p), "trip_scope": trip_scope})


@mcp.tool()
async def tta_dashboard_group(consignor_id: int = 0, by: str = "transporter", min_trips: int = 1, date_from: str = "", date_to: str = "",
                              transporters: str = "", destinations: str = "", vehicle_categories: str = "",
                              own_market: str = "", consignors: str = "",
                              consignees: str = "", vehicles: str = "", drivers: str = "",
                              device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """Scorecard grouped by `by`: transporter / destination / vehicle_category / own_market / consignor /
    consignee (customer) / ship_to_site / device_type. Aliases: by='customer'->consignee, by='ship-to-site'->ship_to_site.
    Each row has trips (volume), otd_pct, transit, detention, distance, speed, GPS uptime. Scoped to consignor_id when set."""
    p = _dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)
    p.update({"by": by, "min_trips": min_trips})
    return await _get("/tta/dashboard/group", {**(p), "trip_scope": trip_scope})


@mcp.tool()
async def tta_dashboard_funnel(consignor_id: int = 0, date_from: str = "", date_to: str = "", transporters: str = "",
                               destinations: str = "", vehicle_categories: str = "",
                               own_market: str = "", consignors: str = "",
                              consignees: str = "", vehicles: str = "", drivers: str = "",
                              device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """Trip lifecycle milestone funnel (booked → dispatched → arrived → delivered). Scoped to consignor_id when set."""
    return await _get("/tta/dashboard/funnel", {**(_dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)), "trip_scope": trip_scope})


@mcp.tool()
async def tta_dashboard_geo(consignor_id: int = 0, date_from: str = "", date_to: str = "", transporters: str = "",
                            destinations: str = "", vehicle_categories: str = "",
                            own_market: str = "", consignors: str = "",
                            consignees: str = "", vehicles: str = "", drivers: str = "",
                            device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """Destination bubbles (offline-geocoded) + unmapped list + origin. Scoped to consignor_id when set."""
    return await _get("/tta/dashboard/geo", {**(_dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)), "trip_scope": trip_scope})


@mcp.tool()
async def tta_dashboard_records(consignor_id: int = 0, limit: int = 200, date_from: str = "", date_to: str = "", transporters: str = "",
                                destinations: str = "", vehicle_categories: str = "",
                                own_market: str = "", consignors: str = "",
                              consignees: str = "", vehicles: str = "", drivers: str = "",
                              device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """Raw filtered trip records (the drill-down behind the dashboard counts). Scoped to consignor_id when set."""
    p = _dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)
    p["limit"] = limit
    return await _get("/tta/dashboard/records", {**(p), "trip_scope": trip_scope})


@mcp.tool()
async def tta_dashboard_outliers(consignor_id: int = 0, z: float = 3.0, date_from: str = "", date_to: str = "", transporters: str = "",
                                 destinations: str = "", vehicle_categories: str = "",
                                 own_market: str = "", consignors: str = "",
                              consignees: str = "", vehicles: str = "", drivers: str = "",
                              device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """Statistical outlier trips (|z| ≥ threshold on transit/detention/speed). Scoped to consignor_id when set."""
    p = _dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)
    p["z"] = z
    return await _get("/tta/dashboard/outliers", {**(p), "trip_scope": trip_scope})


@mcp.tool()
async def tta_dashboard_fleet(consignor_id: int = 0, date_from: str = "", date_to: str = "", transporters: str = "",
                              destinations: str = "", vehicle_categories: str = "",
                              own_market: str = "", consignors: str = "",
                              consignees: str = "", vehicles: str = "", drivers: str = "",
                              device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """Fleet mix / device-type / vehicle-category breakdowns for the filtered window. Scoped to consignor_id when set."""
    return await _get("/tta/dashboard/fleet", {**(_dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)), "trip_scope": trip_scope})


@mcp.tool()
async def tta_dashboard_distribution(metric: str, consignor_id: int = 0, date_from: str = "", date_to: str = "", transporters: str = "",
                                     destinations: str = "", vehicle_categories: str = "",
                                     own_market: str = "", consignors: str = "",
                              consignees: str = "", vehicles: str = "", drivers: str = "",
                              device_types: str = "", asset_makes: str = "", trip_scope: str = "") -> dict:
    """Histogram/ECDF distribution of a metric (e.g. transit_hours, detention_hours, speed). Scoped to consignor_id when set."""
    p = _dash_filters(consignor_id, date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors, consignees, vehicles, drivers, device_types, asset_makes)
    p["metric"] = metric
    return await _get("/tta/dashboard/distribution", {**(p), "trip_scope": trip_scope})


# ── Consignors / Consignees ──────────────────────────────────────────────────

@mcp.tool()
async def list_consignors(trip_scope: str = "") -> dict:
    """All consignors (tenants) with trip counts — the multi-consignor roster. Use a returned id as `consignor_id` to scope other tools."""
    return await _get("/consignors", {"trip_scope": trip_scope})


@mcp.tool()
async def consignors_overview(trip_scope: str = "") -> dict:
    """Cross-consignor rollup overview (share of trips, KPIs per consignor). Intentionally spans all consignors."""
    return await _get("/consignors/overview", {"trip_scope": trip_scope})


@mcp.tool()
async def get_consignor(consignor_id: int) -> dict:
    """A single consignor's summary."""
    return await _get(f"/consignors/{consignor_id}")


@mcp.tool()
async def get_consignor_detail(consignor_id: int, trip_scope: str = "") -> dict:
    """A consignor's detailed profile: top routes, transporters, trend."""
    return await _get(f"/consignors/{consignor_id}/detail", {"trip_scope": trip_scope})


@mcp.tool()
async def list_consignees(consignor_id: int = 0, search: str = "", trip_scope: str = "") -> dict:
    """Consignees (delivery customers) for one consignor (or all), optionally filtered by search."""
    return await _get("/consignees", {**(_scope(consignor_id, search=search)), "trip_scope": trip_scope})


@mcp.tool()
async def get_consignee(name: str, consignor_id: int = 0, trip_scope: str = "") -> dict:
    """A single consignee's profile and trip history, scoped to one consignor (or all)."""
    return await _get(f"/consignees/{name}", {**(_scope(consignor_id)), "trip_scope": trip_scope})


# ── Locations ────────────────────────────────────────────────────────────────

@mcp.tool()
async def list_locations(search: str = "", limit: int = 50) -> dict:
    """Location master (origins/destinations), optionally filtered by search. Shared reference data (not consignor-scoped)."""
    return await _get("/locations", {"search": search, "limit": limit})


@mcp.tool()
async def get_route_stats(origin: str, destination: str, consignor_id: int = 0, trip_scope: str = "") -> dict:
    """Aggregate stats for a specific origin→destination location pair, scoped to one consignor (or all)."""
    return await _get("/locations/route-stats", {**(_scope(consignor_id, origin=origin, destination=destination)), "trip_scope": trip_scope})


# ── TMS API Sync (status only) ───────────────────────────────────────────────

@mcp.tool()
async def sync_status() -> dict:
    """Current TMS API sync scheduler status (enabled, interval, last run). Global admin — not consignor-scoped."""
    return await _get("/tta/sync/status")


@mcp.tool()
async def sync_runs(limit: int = 20) -> dict:
    """Recent TMS sync run history. Global admin — not consignor-scoped."""
    return await _get("/tta/sync/runs", {"limit": limit})


@mcp.tool()
async def sync_logs(limit: int = 100, kind: str = "", errors_only: bool = False) -> dict:
    """TMS sync log lines (optionally only errors). Global admin — not consignor-scoped."""
    return await _get("/tta/sync/logs", {"limit": limit, "kind": kind, "errors_only": errors_only})


# ── Pilferage hotspots (read-only) ───────────────────────────────────────────
#
# IMPORTANT for any model calling these: the output is an INVESTIGATION QUEUE,
# never a finding of theft. It ranks coordinates that attract repeated stops by
# many vehicles across many carriers. Innocent explanations (dhabas, fuel stops,
# driver rest, traffic, breakdowns, GPS outages) are common and are only partly
# filtered. Present results as leads requiring physical verification, and never
# assert or imply that a named carrier, driver or vehicle has stolen anything.
#
# Writes (extract / refresh / label) are deliberately NOT exposed: a rebuild is
# a minutes-long batch op, and an investigator verdict is a human judgement with
# an audit trail, not something a chatbot should record.

@mcp.tool()
async def get_pilferage_hotspots(consignor_id: int = 0, limit: int = 25,
                                 include_low_support: bool = False,
                                 include_amenities: bool = False, trip_scope: str = "") -> dict:
    """Ranked queue of locations that attract unexplained repeated stops.

    Each row is a coordinate where many distinct vehicles from many distinct
    carriers stop repeatedly, after plants, consignees and named nodes have been
    filtered out. Scored on distinct carriers, distinct vehicles, isolation from
    any named node, dwell time in the 30-60 min band, and night share.

    THIS IS NOT EVIDENCE OF THEFT — it is anomalous stopping. Report each as a
    lead to investigate. `include_low_support` reveals clusters with too few
    stops to be meaningful; `include_amenities` reveals ones next to a known
    fuel stop, dhaba, toll or parking area. Both are hidden by default.
    """
    return await _get("/hotspots", {**(_scope(consignor_id, limit=limit,
                                          include_low_support=include_low_support,
                                          include_amenities=include_amenities)), "trip_scope": trip_scope})


@mcp.tool()
async def get_pilferage_hotspot_detail(cluster_id: int, consignor_id: int = 0) -> dict:
    """Evidence pack for one hotspot: member stops, the trips and vehicles
    behind them, per-carrier mix, and the hour-of-day profile.

    Use this before saying anything specific about a location — the queue row
    alone does not show who stopped there or when.
    """
    return await _get(f"/hotspots/{cluster_id}", _scope(consignor_id))


@mcp.tool()
async def get_pilferage_hotspot_status(consignor_id: int = 0) -> dict:
    """How much history the hotspot ranking rests on: stop corpus size, trips
    covered, extraction backlog, cluster count and last build time.

    Always check this before presenting the queue with confidence — a ranking
    built from a few weeks of data is far weaker than one built from a year.
    """
    return await _get("/hotspots/status", _scope(consignor_id))


# ── Admin (safe, idempotent) ─────────────────────────────────────────────────

@mcp.tool()
async def get_migration_status() -> dict:
    """Database row counts for all tables — verify data is loaded. Global admin — not consignor-scoped."""
    return await _get("/migrate/status")


@mcp.tool()
async def refresh_summaries() -> dict:
    """Refresh all summary tables (driver, route, vehicle, daily, time patterns). Idempotent POST. Global admin — not consignor-scoped."""
    # Production chatbot is public with no login and reaches the backend
    # directly (not via nginx's admin rule), so it must not trigger writes.
    if os.getenv("MCP_READ_ONLY", "0") == "1":
        return {"status": "refused", "reason": "admin actions are disabled in the public chatbot"}
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(f"{BACKEND_URL}/migrate/refresh-summaries")
        r.raise_for_status()
        return r.json()


def _an(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "",
        transporters: str = "", destinations: str = "", origins: str = "", consignees: str = "", **extra) -> dict:
    """Analytics filter params for the /ops, /transporters, /routes and /drilldown tools."""
    return {**_dash_filters(consignor_id, date_from, date_to, transporters, destinations, consignees=consignees),
            "origins": origins, "trip_scope": trip_scope, **extra}


# ── Route analysis (one origin -> destination lane) ──────────────────────────

@mcp.tool()
async def list_lanes(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "",
                     search: str = "", sort_by: str = "trips", sort_order: str = "desc",
                     page: int = 1, limit: int = 20) -> dict:
    """Origin -> destination lanes with trips, arrived trips, typical transit, average km,
    destination detention and carrier count. One feed per call (trip_scope ZONAL default / LOCAL)."""
    return await _get("/routes/lanes", _scope(consignor_id, date_from=date_from, date_to=date_to, trip_scope=trip_scope,
                                              search=search, sort_by=sort_by, sort_order=sort_order, page=page, limit=limit))


@mcp.tool()
async def get_lane(origin: str, destination: str, consignor_id: int = 0, date_from: str = "", date_to: str = "",
                   trip_scope: str = "") -> dict:
    """Every Route Detail KPI for one lane: usual journey time, overview, lane summary, top / best /
    weakest transporters and ranking, best route and route choice, delay & detention, halts and
    stops, long unplanned halts, suspicious stops, GPS going dark, planning and weekly trends."""
    return await _get("/routes/lane", _scope(consignor_id, origin=origin, destination=destination,
                                             date_from=date_from, date_to=date_to, trip_scope=trip_scope))


@mcp.tool()
async def get_lane_trips(origin: str, destination: str, consignor_id: int = 0, date_from: str = "", date_to: str = "",
                         trip_scope: str = "") -> dict:
    """The trip-level record behind every get_lane figure, with each input value and its source column."""
    return await _get("/routes/lane/trips", _scope(consignor_id, origin=origin, destination=destination,
                                                   date_from=date_from, date_to=date_to, trip_scope=trip_scope))


@mcp.tool()
async def get_halt_evidence(trip_id: int, from_time: str, to_time: str, consignor_id: int = 0) -> dict:
    """Proof for a flagged halt or GPS gap: the trip's record and every raw GPS point between
    from_time and to_time ('YYYY-MM-DD HH:MM')."""
    return await _get("/routes/evidence", _scope(consignor_id, trip_id=trip_id, **{"from": from_time, "to": to_time}))


# ── Transporters ─────────────────────────────────────────────────────────────

@mcp.tool()
async def list_transporters(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "",
                            search: str = "", min_trips: int = 3) -> dict:
    """Every carrier with KPIs, composite score, grade and rank, plus the fleet benchmark medians."""
    return await _get("/transporters", _an(consignor_id, date_from, date_to, trip_scope, search=search, min_trips=min_trips))


@mcp.tool()
async def get_transporter(name: str, consignor_id: int = 0, date_from: str = "", date_to: str = "",
                          trip_scope: str = "", min_trips: int = 3) -> dict:
    """One carrier's profile: KPIs vs the fleet median, insights, monthly trend, lanes, vehicles, drivers, peers."""
    return await _get(f"/transporters/{name}", _an(consignor_id, date_from, date_to, trip_scope, min_trips=min_trips))


@mcp.tool()
async def compare_transporters(names: str, consignor_id: int = 0, date_from: str = "", date_to: str = "",
                               trip_scope: str = "", granularity: str = "M", min_trips: int = 3) -> dict:
    """Head-to-head benchmark of 2-4 carriers; names separated by '||'."""
    return await _get("/transporters/compare", _an(consignor_id, date_from, date_to, trip_scope, names=names,
                                                   granularity=granularity, min_trips=min_trips))


@mcp.tool()
async def transporters_overview(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "",
                                top: int = 8, granularity: str = "M", min_trips: int = 3, lane_limit: int = 15) -> dict:
    """Cross-carrier comparison: volume / on-time / transit trends, consistency, spreads, single-carrier lanes."""
    return await _get("/transporters/analytics/overview", _an(consignor_id, date_from, date_to, trip_scope, top=top,
                                                              granularity=granularity, min_trips=min_trips, lane_limit=lane_limit))


# ── Operations ───────────────────────────────────────────────────────────────

@mcp.tool()
async def ops_cycle_split(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "",
                          outcome: str = "all") -> dict:
    """Share of the trip cycle by stage (booking to dispatch, driving, stoppage, unloading wait) over closed trips.
    outcome: all | on_time | late."""
    return await _get("/ops/cycle-split", _an(consignor_id, date_from, date_to, trip_scope, outcome=outcome))


@mcp.tool()
async def ops_route_performance(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Lanes with 5+ completed trips in the 7 days ending date_to vs the week before: trips, share, on time,
    typical and 9-in-10 transit, predictability, best transporter."""
    return await _get("/ops/route-performance", _an(consignor_id, date_from, date_to, trip_scope))


@mcp.tool()
async def ops_compliance(by: str = "destination", consignor_id: int = 0, date_from: str = "", date_to: str = "",
                         trip_scope: str = "") -> dict:
    """Deliveries against SDA (standard days allowed, derived from the ETA) by destination or consignee, worst first."""
    return await _get("/ops/compliance", _an(consignor_id, date_from, date_to, trip_scope, by=by))


@mcp.tool()
async def ops_sda(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """The SDA derived per destination from the ETA: days, agreement % and trips."""
    return await _get("/ops/sda", _an(consignor_id, date_from, date_to, trip_scope))


@mcp.tool()
async def ops_tat(group_by: str = "transporter", target_hours: float = 12, consignor_id: int = 0,
                  date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Turnaround: plant time (booking to dispatch) against target_hours and full cycle (booking to release),
    by transporter | route | destination | customer | works | vehicle_type."""
    return await _get("/ops/tat", _an(consignor_id, date_from, date_to, trip_scope, group_by=group_by, target_hours=target_hours))


@mcp.tool()
async def ops_unloading(limit_hours: float = 6, consignor_id: int = 0, date_from: str = "", date_to: str = "",
                        trip_scope: str = "") -> dict:
    """Unloading wait at the consignee against limit_hours: share within, time bands, consignees most over."""
    return await _get("/ops/unloading", _an(consignor_id, date_from, date_to, trip_scope, limit_hours=limit_hours))


@mcp.tool()
async def ops_vendors(by: str = "route", key: str = "", min_trips: int = 5, consignor_id: int = 0,
                      date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Best and worst 5 transporters by on-time %; by route or customer, key = one lane or consignee (empty = all)."""
    return await _get("/ops/vendors", _an(consignor_id, date_from, date_to, trip_scope, by=by, key=key, min_trips=min_trips))


@mcp.tool()
async def ops_fleet_mix(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Hired (market) vs owned vehicles: volume and how each performs."""
    return await _get("/ops/fleet-mix", _an(consignor_id, date_from, date_to, trip_scope))


# ── Analytics charts not covered above ───────────────────────────────────────

@mcp.tool()
async def tta_dashboard_boxplot(group_by: str = "transporter", metric: str = "transit_hours", top: int = 10,
                                consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Per-group spread of a metric (quartiles, whiskers, outlier sample)."""
    return await _get("/tta/dashboard/boxplot", _an(consignor_id, date_from, date_to, trip_scope, group_by=group_by, metric=metric, top=top))


@mcp.tool()
async def tta_dashboard_correlation(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Correlation matrix over the numeric trip metrics."""
    return await _get("/tta/dashboard/correlation", _an(consignor_id, date_from, date_to, trip_scope))


@mcp.tool()
async def tta_dashboard_departure_rhythm(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Trips by weekday x departure hour."""
    return await _get("/tta/dashboard/heatmap/dow-hour", _an(consignor_id, date_from, date_to, trip_scope))


@mcp.tool()
async def tta_dashboard_heatmap(rows: str = "transporter", cols: str = "dept_month", metric: str = "otd_pct", top: int = 12,
                                consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Top-N rows x period heatmap of one metric."""
    return await _get("/tta/dashboard/heatmap/pivot", _an(consignor_id, date_from, date_to, trip_scope, rows=rows, cols=cols, metric=metric, top=top))


# ── Drill-down, geofences, driver alerts ─────────────────────────────────────

@mcp.tool()
async def drilldown_catalog(surface: str = "", source: str = "") -> dict:
    """Every drillable KPI key with its columns and filters (use a key with drilldown_rows)."""
    return await _get("/drilldown/catalog", {"surface": surface, "source": source})


@mcp.tool()
async def drilldown_rows(kpi_key: str, consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "",
                         mode: str = "exceptions", limit: int = 100, offset: int = 0, search: str = "") -> dict:
    """The trips behind one KPI (kpi_key from drilldown_catalog, e.g. 'analytics.otd_pct')."""
    return await _get(f"/drilldown/{kpi_key}", _an(consignor_id, date_from, date_to, trip_scope, mode=mode,
                                                   limit=limit, offset=offset, search=search))


@mcp.tool()
async def list_geofences(consignor_id: int = 0, role: str = "", q: str = "", limit: int = 200) -> dict:
    """Plant and customer geofences (boundaries used for origin detention)."""
    return await _get("/geofences", _scope(consignor_id, role=role, q=q, limit=limit))


@mcp.tool()
async def geofence_kpis(consignor_id: int = 0, date_from: str = "", date_to: str = "", trip_scope: str = "") -> dict:
    """Geofence KPI block (origin detention and related) with the coverage behind every value."""
    return await _get("/geofences/kpis", _scope(consignor_id, date_from=date_from, date_to=date_to, trip_scope=trip_scope))


@mcp.tool()
async def get_geofence(fence_id: int, consignor_id: int = 0) -> dict:
    """One geofence."""
    return await _get(f"/geofences/{fence_id}", _scope(consignor_id))


@mcp.tool()
async def validate_geofence(fence_id: int, limit_trips: int = 200, consignor_id: int = 0) -> dict:
    """Evidence that a fence is drawn where trucks actually go."""
    return await _get(f"/geofences/{fence_id}/validate", _scope(consignor_id, limit_trips=limit_trips))


@mcp.tool()
async def get_driver_alerts(driver_id: int, consignor_id: int = 0, window: str = "all", date_from: str = "",
                            date_to: str = "", trip_scope: str = "") -> dict:
    """Driver safety alerts from GPS (overspeed, harsh driving, long stops, night driving) with the safety score."""
    return await _get(f"/drivers/{driver_id}/alerts", _scope(consignor_id, window=window, date_from=date_from,
                                                             date_to=date_to, trip_scope=trip_scope))


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8002)
