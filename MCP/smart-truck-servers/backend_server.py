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
  * Destructive/admin operations (upload, purge, backup, settings writes) are
    intentionally NOT exposed — a chatbot should never trigger them. The only
    write kept is the idempotent summary refresh.
  * Every path mirrors the FastAPI route 1:1; BACKEND_URL points at /api/v1.
"""
from fastmcp import FastMCP
import httpx
import os

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000/api/v1")

mcp = FastMCP("SmartTruckBackend")


async def _get(path: str, params: dict | None = None) -> dict | list:
    """GET request to the backend API (drops None/empty params)."""
    clean = {k: v for k, v in (params or {}).items() if v not in (None, "", 0) or k in ("limit", "page")}
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.get(f"{BACKEND_URL}{path}", params=clean)
        r.raise_for_status()
        return r.json()


def _dash_filters(date_from: str = "", date_to: str = "", transporters: str = "",
                  destinations: str = "", vehicle_categories: str = "", own_market: str = "",
                  consignors: str = "") -> dict:
    """Shared TTA-dashboard filter params (multi-values are ||-separated)."""
    return {
        "date_from": date_from, "date_to": date_to, "transporters": transporters,
        "destinations": destinations, "vehicle_categories": vehicle_categories,
        "own_market": own_market, "consignors": consignors,
    }


# ── Fleet Dashboard ───────────────────────────────────────────────────────────

@mcp.tool()
async def get_fleet_summary(date_from: str = "", date_to: str = "") -> dict:
    """Fleet-wide summary: total trips, drivers, vehicles, distance, avg speed, ETA
    success rate. Optional date_from/date_to (YYYY-MM-DD) restrict to that window."""
    return await _get("/dashboard/summary", {"date_from": date_from, "date_to": date_to})


@mcp.tool()
async def get_daily_trend(days: int = 30, date_from: str = "", date_to: str = "") -> dict:
    """Daily fleet stats. With date_from/date_to → that span; else the last `days` days."""
    return await _get("/dashboard/daily-trend", {"days": days, "date_from": date_from, "date_to": date_to})


@mcp.tool()
async def get_top_drivers(limit: int = 10, date_from: str = "", date_to: str = "") -> dict:
    """Top drivers by trips. A date range recomputes live from trips in that window."""
    return await _get("/dashboard/top-drivers", {"limit": limit, "date_from": date_from, "date_to": date_to})


@mcp.tool()
async def get_route_heatmap(limit: int = 20, date_from: str = "", date_to: str = "") -> dict:
    """Busiest origin→destination pairs, optionally within a date window."""
    return await _get("/dashboard/route-heatmap", {"limit": limit, "date_from": date_from, "date_to": date_to})


@mcp.tool()
async def get_active_drivers(date_from: str = "", date_to: str = "", limit: int = 200) -> dict:
    """Drivers with ≥1 trip in the window — the list behind the 'Active Drivers' KPI."""
    return await _get("/dashboard/active-drivers", {"date_from": date_from, "date_to": date_to, "limit": limit})


@mcp.tool()
async def get_active_vehicles(date_from: str = "", date_to: str = "", limit: int = 200) -> dict:
    """Vehicles with ≥1 trip in the window — the list behind the 'Vehicles' KPI."""
    return await _get("/dashboard/active-vehicles", {"date_from": date_from, "date_to": date_to, "limit": limit})


@mcp.tool()
async def get_recent_trips(date_from: str = "", date_to: str = "", limit: int = 200) -> dict:
    """Trips in the window — the list behind the 'Total Trips' KPI drill-down."""
    return await _get("/dashboard/recent-trips", {"date_from": date_from, "date_to": date_to, "limit": limit})


@mcp.tool()
async def get_recent_alerts(limit: int = 20) -> dict:
    """Recent fleet alerts (anomalies, delays, issues)."""
    return await _get("/dashboard/alerts/recent", {"limit": limit})


# ── Drivers ──────────────────────────────────────────────────────────────────

@mcp.tool()
async def list_drivers(page: int = 1, limit: int = 20, search: str = "", sort_by: str = "total_trips", sort_order: str = "desc") -> dict:
    """List drivers with pagination. Search by name. Sort by total_trips, eta_success_rate, avg_speed_kmh."""
    return await _get("/drivers", {"page": page, "limit": limit, "sort_by": sort_by, "sort_order": sort_order, "search": search})


@mcp.tool()
async def get_driver_detail(driver_id: int) -> dict:
    """Detailed driver profile: summary stats, recent trips, vehicles used, frequent routes."""
    return await _get(f"/drivers/{driver_id}")


@mcp.tool()
async def get_driver_trips(driver_id: int, page: int = 1, limit: int = 20) -> dict:
    """Paginated trips for a specific driver."""
    return await _get(f"/drivers/{driver_id}/trips", {"page": page, "limit": limit})


@mcp.tool()
async def get_driver_trend(driver_id: int, group_by: str = "month", date_from: str = "", date_to: str = "") -> dict:
    """Driver performance trend over time. group_by: month, week, or day."""
    return await _get(f"/drivers/{driver_id}/trend", {"group_by": group_by, "date_from": date_from, "date_to": date_to})


@mcp.tool()
async def get_driver_driving_pattern(driver_id: int) -> dict:
    """Driver waypoint-based driving patterns: hourly activity, speed distribution, daily patterns."""
    return await _get(f"/drivers/{driver_id}/driving-pattern")


# ── Vehicles ─────────────────────────────────────────────────────────────────

@mcp.tool()
async def list_vehicles(page: int = 1, limit: int = 20, search: str = "", sort_by: str = "total_trips", sort_order: str = "desc") -> dict:
    """List vehicles with pagination. Search by asset ID. Sort by total_trips, total_distance_km."""
    return await _get("/vehicles", {"page": page, "limit": limit, "sort_by": sort_by, "sort_order": sort_order, "search": search})


@mcp.tool()
async def get_vehicle_detail(vehicle_id: int) -> dict:
    """Vehicle details: summary stats, drivers who used it, recent trips."""
    return await _get(f"/vehicles/{vehicle_id}")


@mcp.tool()
async def get_vehicle_trips(vehicle_id: int, page: int = 1, limit: int = 20) -> dict:
    """Paginated trips for a specific vehicle."""
    return await _get(f"/vehicles/{vehicle_id}/trips", {"page": page, "limit": limit})


# ── Trips (legacy fact table) ────────────────────────────────────────────────

@mcp.tool()
async def list_trips(
    page: int = 1, limit: int = 20,
    driver_id: int = 0, vehicle_id: int = 0,
    origin: str = "", destination: str = "",
    trip_status: str = "", eta_met: str = "",
    date_from: str = "", date_to: str = ""
) -> dict:
    """List trips with filters: driver_id, vehicle_id, origin, destination, trip_status, eta_met (yes/no), date range."""
    params = {"page": page, "limit": limit, "origin": origin, "destination": destination,
              "trip_status": trip_status, "eta_met": eta_met, "date_from": date_from, "date_to": date_to}
    if driver_id:
        params["driver_id"] = driver_id
    if vehicle_id:
        params["vehicle_id"] = vehicle_id
    return await _get("/trips", params)


@mcp.tool()
async def get_trip_stats() -> dict:
    """Trip statistics: total, completed, active, avg duration, avg speed, ETA success rate."""
    return await _get("/trips/stats")


@mcp.tool()
async def get_trip_detail(trip_id: int) -> dict:
    """Full trip detail with waypoints, driver info, vehicle info, customer info."""
    return await _get(f"/trips/{trip_id}")


# ── Routes Analysis ──────────────────────────────────────────────────────────

@mcp.tool()
async def list_routes(page: int = 1, limit: int = 20, search: str = "", sort_by: str = "trip_count", sort_order: str = "desc") -> dict:
    """List routes (origin-destination pairs) with stats. Sort by trip_count, avg_duration_hours."""
    return await _get("/routes", {"page": page, "limit": limit, "sort_by": sort_by, "sort_order": sort_order, "search": search})


@mcp.tool()
async def get_route_detail(origin: str, destination: str) -> dict:
    """Detailed route analysis: time patterns, top drivers, recent trips for an origin-destination pair."""
    return await _get("/routes/detail", {"origin": origin, "destination": destination})


# ── TTA Trips & GPS ──────────────────────────────────────────────────────────

@mcp.tool()
async def tta_status() -> dict:
    """TTA ingestion status: row counts for tta_trips / metrics / GPS and last upload."""
    return await _get("/tta/status")


@mcp.tool()
async def list_tta_trips(page: int = 1, page_size: int = 25, search: str = "", status: str = "") -> dict:
    """List TTA trips (paginated). Search by trip no / vehicle / route; filter by status."""
    return await _get("/tta/trips", {"page": page, "page_size": page_size, "search": search, "status": status})


@mcp.tool()
async def get_tta_trip(trip_no: int) -> dict:
    """Full TTA trip record: metrics, route, timings, device and GPS summary."""
    return await _get(f"/tta/trips/{trip_no}")


@mcp.tool()
async def get_tta_trip_analysis(trip_no: int) -> dict:
    """Derived per-trip analysis (transit, detention, speed profile, milestones)."""
    return await _get(f"/tta/trips/{trip_no}/analysis")


@mcp.tool()
async def get_tta_plant_delay(trip_no: int, insights: bool = True, radius_km: float = 25.0, benchmark_min: int = 240) -> dict:
    """GPS-reconstructed in-plant delay bundle for a trip (KPIs, station leaderboard, AI insight)."""
    return await _get(f"/tta/trips/{trip_no}/plant-delay",
                      {"insights": insights, "radius_km": radius_km, "benchmark_min": benchmark_min})


@mcp.tool()
async def get_tta_trip_weather(trip_no: int) -> dict:
    """Weather conditions reconstructed along a trip's GPS track."""
    return await _get(f"/tta/trips/{trip_no}/weather")


@mcp.tool()
async def get_tta_trip_gps(trip_no: int, max_points: int = 2000) -> dict:
    """Raw GPS ping track for a trip (down-sampled to max_points)."""
    return await _get(f"/tta/trips/{trip_no}/gps", {"max_points": max_points})


@mcp.tool()
async def compare_tta_trips(trips: str) -> dict:
    """Side-by-side comparison of multiple TTA trips. `trips` = comma-separated trip numbers."""
    return await _get("/tta/compare", {"trips": trips})


@mcp.tool()
async def list_waypoints(page: int = 1, page_size: int = 25, search: str = "", sort: str = "stopped_min") -> dict:
    """Waypoint registry with accumulated standstill patterns. Search by waypoint/state; sort column."""
    return await _get("/tta/waypoints", {"page": page, "page_size": page_size, "search": search, "sort": sort})


@mcp.tool()
async def get_waypoint(waypoint_id: int) -> dict:
    """A single waypoint's full analysis pattern plus the per-trip visits behind it."""
    return await _get(f"/tta/waypoints/{waypoint_id}")


@mcp.tool()
async def get_waypoint_analytics(limit: int = 20) -> dict:
    """Top waypoints by accumulated standstill (network-wide leaderboard)."""
    return await _get("/tta/analytics/waypoints", {"limit": limit})


@mcp.tool()
async def get_waypoint_heatmap(mode: str = "stopped") -> dict:
    """Waypoint geo heatmap points (mode: stopped / trips / …)."""
    return await _get("/tta/analytics/heatmap", {"mode": mode})


@mcp.tool()
async def get_waypoint_hours(top_n: int = 15) -> dict:
    """Standstill-by-hour profile for the top_n waypoints."""
    return await _get("/tta/analytics/waypoint-hours", {"top_n": top_n})


@mcp.tool()
async def get_waypoint_states() -> dict:
    """Waypoint counts / standstill aggregated by state."""
    return await _get("/tta/analytics/states")


# ── TTA Analytics Dashboard (shared filters) ─────────────────────────────────

@mcp.tool()
async def tta_dashboard_meta() -> dict:
    """Filter option lists (transporters/destinations/vehicles/consignors) + dataset date bounds."""
    return await _get("/tta/dashboard/meta")


@mcp.tool()
async def tta_dashboard_kpis(date_from: str = "", date_to: str = "", transporters: str = "",
                             destinations: str = "", vehicle_categories: str = "",
                             own_market: str = "", consignors: str = "") -> dict:
    """TTA KPI block (trips, OTD, transit, detention, km, violations…) with previous-window deltas."""
    return await _get("/tta/dashboard/kpis", _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors))


@mcp.tool()
async def tta_dashboard_timeseries(granularity: str = "D", date_from: str = "", date_to: str = "",
                                   transporters: str = "", destinations: str = "", vehicle_categories: str = "",
                                   own_market: str = "", consignors: str = "") -> dict:
    """Daily/weekly/monthly trend aggregates. granularity: D, W or M."""
    p = _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors)
    p["granularity"] = granularity
    return await _get("/tta/dashboard/timeseries", p)


@mcp.tool()
async def tta_dashboard_group(by: str = "transporter", min_trips: int = 1, date_from: str = "", date_to: str = "",
                              transporters: str = "", destinations: str = "", vehicle_categories: str = "",
                              own_market: str = "", consignors: str = "") -> dict:
    """Scorecard grouped by transporter / destination / vehicle_category / own_market / consignor / device_type."""
    p = _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors)
    p.update({"by": by, "min_trips": min_trips})
    return await _get("/tta/dashboard/group", p)


@mcp.tool()
async def tta_dashboard_funnel(date_from: str = "", date_to: str = "", transporters: str = "",
                               destinations: str = "", vehicle_categories: str = "",
                               own_market: str = "", consignors: str = "") -> dict:
    """Trip lifecycle milestone funnel (booked → dispatched → arrived → delivered)."""
    return await _get("/tta/dashboard/funnel", _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors))


@mcp.tool()
async def tta_dashboard_geo(date_from: str = "", date_to: str = "", transporters: str = "",
                            destinations: str = "", vehicle_categories: str = "",
                            own_market: str = "", consignors: str = "") -> dict:
    """Destination bubbles (offline-geocoded) + unmapped list + origin."""
    return await _get("/tta/dashboard/geo", _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors))


@mcp.tool()
async def tta_dashboard_records(limit: int = 200, date_from: str = "", date_to: str = "", transporters: str = "",
                                destinations: str = "", vehicle_categories: str = "",
                                own_market: str = "", consignors: str = "") -> dict:
    """Raw filtered trip records (the drill-down behind the dashboard counts)."""
    p = _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors)
    p["limit"] = limit
    return await _get("/tta/dashboard/records", p)


@mcp.tool()
async def tta_dashboard_outliers(z: float = 3.0, date_from: str = "", date_to: str = "", transporters: str = "",
                                 destinations: str = "", vehicle_categories: str = "",
                                 own_market: str = "", consignors: str = "") -> dict:
    """Statistical outlier trips (|z| ≥ threshold on transit/detention/speed)."""
    p = _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors)
    p["z"] = z
    return await _get("/tta/dashboard/outliers", p)


@mcp.tool()
async def tta_dashboard_fleet(date_from: str = "", date_to: str = "", transporters: str = "",
                              destinations: str = "", vehicle_categories: str = "",
                              own_market: str = "", consignors: str = "") -> dict:
    """Fleet mix / device-type / vehicle-category breakdowns for the filtered window."""
    return await _get("/tta/dashboard/fleet", _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors))


@mcp.tool()
async def tta_dashboard_distribution(metric: str, date_from: str = "", date_to: str = "", transporters: str = "",
                                     destinations: str = "", vehicle_categories: str = "",
                                     own_market: str = "", consignors: str = "") -> dict:
    """Histogram/ECDF distribution of a metric (e.g. transit_hours, detention_hours, speed)."""
    p = _dash_filters(date_from, date_to, transporters, destinations, vehicle_categories, own_market, consignors)
    p["metric"] = metric
    return await _get("/tta/dashboard/distribution", p)


# ── Consignors / Consignees ──────────────────────────────────────────────────

@mcp.tool()
async def list_consignors() -> dict:
    """All consignors (tenants) with trip counts — the multi-consignor roster."""
    return await _get("/consignors")


@mcp.tool()
async def consignors_overview() -> dict:
    """Cross-consignor rollup overview (share of trips, KPIs per consignor)."""
    return await _get("/consignors/overview")


@mcp.tool()
async def get_consignor(consignor_id: int) -> dict:
    """A single consignor's summary."""
    return await _get(f"/consignors/{consignor_id}")


@mcp.tool()
async def get_consignor_detail(consignor_id: int) -> dict:
    """A consignor's detailed profile: top routes, transporters, trend."""
    return await _get(f"/consignors/{consignor_id}/detail")


@mcp.tool()
async def list_consignees(search: str = "") -> dict:
    """Consignees (delivery customers), optionally filtered by search."""
    return await _get("/consignees", {"search": search})


@mcp.tool()
async def get_consignee(name: str) -> dict:
    """A single consignee's profile and trip history."""
    return await _get(f"/consignees/{name}")


# ── Locations ────────────────────────────────────────────────────────────────

@mcp.tool()
async def list_locations(search: str = "", limit: int = 50) -> dict:
    """Location master (origins/destinations), optionally filtered by search."""
    return await _get("/locations", {"search": search, "limit": limit})


@mcp.tool()
async def get_route_stats(origin: str, destination: str) -> dict:
    """Aggregate stats for a specific origin→destination location pair."""
    return await _get("/locations/route-stats", {"origin": origin, "destination": destination})


# ── TMS API Sync (status only) ───────────────────────────────────────────────

@mcp.tool()
async def sync_status() -> dict:
    """Current TMS API sync scheduler status (enabled, interval, last run)."""
    return await _get("/tta/sync/status")


@mcp.tool()
async def sync_runs(limit: int = 20) -> dict:
    """Recent TMS sync run history."""
    return await _get("/tta/sync/runs", {"limit": limit})


@mcp.tool()
async def sync_logs(limit: int = 100, kind: str = "", errors_only: bool = False) -> dict:
    """TMS sync log lines (optionally only errors)."""
    return await _get("/tta/sync/logs", {"limit": limit, "kind": kind, "errors_only": errors_only})


# ── Admin (safe, idempotent) ─────────────────────────────────────────────────

@mcp.tool()
async def get_migration_status() -> dict:
    """Database row counts for all tables — verify data is loaded."""
    return await _get("/migrate/status")


@mcp.tool()
async def refresh_summaries() -> dict:
    """Refresh all summary tables (driver, route, vehicle, daily, time patterns). Idempotent POST."""
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(f"{BACKEND_URL}/migrate/refresh-summaries")
        r.raise_for_status()
        return r.json()


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8002)
