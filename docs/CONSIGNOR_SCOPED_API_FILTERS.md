# Calling the Smart-Truck APIs & MCP tools (consignor scoping + filters)

_For the chatbot and dashboard teams. Last updated 2026-07-24._

## 1. Rule #1 — always pass the consignor

**Every data request must carry the consignor (tenant/entity) id.**

- REST: `?consignor_id=<id>` on every call.
- MCP: `consignor_id=<id>` argument on every tool call.

The id is the consignor's `cnr_id`. It is how the backend restricts a response to one
tenant — there is **no** cross-consignor bleed once it is set. If you **omit** it (or send
`0`), you get the **all-consignor rollup**. Never rely on that for tenant-facing data; treat
a missing consignor as a bug in the caller.

> Chatbot: resolve `consignor_id` from the authenticated user's tenant. Do **not** take it
> from free-form user text, and do not let a user query another tenant's id.

## 2. TTA dashboard endpoints

Paths: `GET /api/v1/tta/dashboard/{kpis|timeseries|group|funnel|geo|records|outliers|fleet|distribution|meta}`

MCP tools: `tta_dashboard_kpis`, `tta_dashboard_timeseries`, `tta_dashboard_group`,
`tta_dashboard_funnel`, `tta_dashboard_geo`, `tta_dashboard_records`,
`tta_dashboard_outliers`, `tta_dashboard_fleet`, `tta_dashboard_distribution`,
`tta_dashboard_meta`.

### Filter vocabulary (all optional except consignor_id)

| Param | Type | Meaning |
|---|---|---|
| `consignor_id` | int | **Required.** Tenant scope (cnr_id). |
| `date_from`, `date_to` | `YYYY-MM-DD` | Departure-date window (inclusive). |
| `transporters` | list | Transporter name. |
| `destinations` | list | Destination **city / node**. |
| `vehicle_categories` | list | Derived category (HEAVY VEHICLE, TRAILER, …). |
| `own_market` | list | Own vs Market. |
| `consignees` | list | **Customer receiving the load** (name; ≠ destination city). |
| `vehicles` | list | Specific vehicle numbers. |
| `drivers` | list | Specific driver names. |
| `device_types` | list | GPS / device type. |
| `asset_makes` | list | Vehicle make. |
| `delivery_status` | list | Provider delivery status. |
| `trip_status` | list | Trip lifecycle status. |
| `trip_scopes` | list | Which eTrans feed the trip came from: `ZONAL` or `LOCAL`. |

- **List params are `||`-joined**, e.g. `drivers=Ravi Kumar||Suresh`.
- `consignors` (free-text) still exists but is **ignored while `consignor_id` is set** — use
  `consignor_id`, not `consignors`, to scope a tenant.
- Unknown params are silently ignored by the backend — only the names above are honoured, so
  don't invent new ones expecting them to filter.

### Not supported: `ship_to_codes` / ship-to-party code

The trip feed does **not** carry a ship-to-party code (confirmed against the source schema),
so there is no such filter. Sending it does nothing. If you have a ship-to control in the UI,
disable it against this backend. (Closest available fields: `consignees` = customer name,
`destinations` = delivery city — neither is a ship-to key.)

### Examples

REST:
```
GET /api/v1/tta/dashboard/kpis?consignor_id=42&date_from=2026-07-01&date_to=2026-07-24&drivers=Ravi%20Kumar||Suresh&device_types=SIM
GET /api/v1/tta/dashboard/records?consignor_id=42&consignees=ACME%20Steel||BlueMetals&vehicles=MH12AB1234
```

MCP:
```
tta_dashboard_kpis(consignor_id=42, date_from="2026-07-01", drivers="Ravi Kumar||Suresh")
tta_dashboard_records(consignor_id=42, consignees="ACME Steel||BlueMetals", vehicles="MH12AB1234")
```

`tta_dashboard_meta(consignor_id=42)` returns the option lists (transporters, destinations,
vehicle categories, consignors, own_market) already narrowed to that consignor — use it to
populate the filter dropdowns.

## 3. The other endpoints/tools

The same `consignor_id` rule applies across the platform — pass it on every call:

- **Fleet dashboard:** `/dashboard/*` — summary, daily-trend, top-drivers, route-heatmap,
  active-drivers, active-vehicles, recent-trips, alerts/recent.
- **Drivers / Vehicles / Trips / Routes:** `/drivers`, `/vehicles`, `/trips`, `/routes` (+ detail).
- **Route Analysis lanes (TTA, both feeds):** `/routes/lanes` and `/routes/lane`. Scoped by
  `cnr_id` before anything else, through the same `apply_filters` as `/tta/dashboard/*`. A lane
  with no trips for the consignor returns **404**, like a per-record endpoint.
- **TTA trips & GPS:** `/tta/trips`, `/tta/trips/{no}` and its analysis/plant-delay/weather/gps,
  `/tta/compare`, `/tta/status`, `/tta/analytics/*`.
- **Consignees:** `/consignees`.

Per-record endpoints (e.g. `/tta/trips/{no}`) return **404** if the record belongs to another
consignor — that is expected, not an error to retry.

Roster/rollup and admin tools are intentionally **not** consignor-scoped: `list_consignors`,
`consignors_overview`, `/locations` master, and the sync/migration status tools.

## 4. Scoping note (important)

`consignor_id` is a plain query param and the backend trusts it as-is — there is currently no
token/identity check on it. The tenant-isolation guarantee therefore depends on **the caller
always setting the correct id and never letting an end user supply another tenant's id.** Set
it server-side from the authenticated session; don't forward a client-supplied value.
