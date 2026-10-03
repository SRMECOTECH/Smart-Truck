# Charts, KPIs & Filters Reference

A map of every chart and KPI on the core surfaces — what each one represents, and
which **filter** controls it. Two filter systems drive the app:

| Filter system | Where it lives | What it controls | Default |
|---|---|---|---|
| **Date Range filter** (calendar + `7D / 30D / 90D / All` presets) | Top of the **Dashboard** (`/`) | Every KPI, trend chart, top-drivers table and drill-down on the Dashboard | **Last 7 days** (rolling), remembered in the browser, auto-refreshes every 5 min |
| **Analytics Filter Bar** (Date range + Transporter + Destination + Vehicle + Own/Market + Consignor + Trip scope) | Top of the **Analytics** suite (`/analytics/*`) | **Every** KPI, chart, table, heatmap and map on **all 9 analytics pages** | No date bound (all data); pick a range to scope |

**Consignor scope** (the `/consignor/:id` URL prefix) additionally scopes every figure everywhere, transparently.

**Trip scope** (`ZONAL` / `LOCAL`) is which eTrans feed a trip came from. The control only
appears once both feeds have landed data — on a single-feed account it would be a dropdown
with one option. Two cautions when comparing the scopes: their valid-trip denominators
differ (local records an arrival on ~51.8% of trips vs zonal's 75.8%), and local trips are
short-haul plant-to-plant runs, so a side-by-side transit or OTD reading is not
like-for-like.

Two conventions apply to every KPI/count on these surfaces:

- 👁 **Eye button** — beside each KPI; hover/click to see *what the KPI means and exactly how it's calculated*.
- 🔎 **Drill-down** — **every KPI is clickable**, scalars included. Clicking opens a
  left half-screen drawer with the rows behind that number: sortable, searchable,
  paged, and exportable to CSV. Rows link to their detail page.

### How a drill-down behaves

- **Exceptions first.** For a rate, the drawer opens on the rows that *broke* it —
  the late trips, the longest detentions, the worst GPS coverage — worst on top,
  with an `Exceptions / All rows` toggle. For an average there is no failing
  subset, so the value is the ordering: worst offender first.
- **It reconciles with the tile.** The drawer counts what the tile counted. It
  reads `74 of 1435 rows`, where 1435 is the KPI's own denominator — so
  `74/1435` is exactly the 5.2% that the 94.8% OTD tile is missing.
- **It drills to the right level**, not always to trips:
  | Tile | Drawer shows |
  |---|---|
  | A count of trips | trips |
  | A count of *things* (carriers, vehicles, destinations) | those entities, ranked |
  | A raw volume (GPS pings) | the next aggregate down — per-waypoint totals |
  | A single trip's metric | that trip's own GPS legs, stops or waypoint visits |

Every drill-down is served by a public, self-describing API so other dashboards
can offer the same ones — see **[DRILLDOWN_API.md](DRILLDOWN_API.md)**.

> **Waypoint-registry KPIs are fleet-wide.** The registry has no consignor
> dimension, so under a `/consignor/:id` scope those drills return an explicit
> "not available for a single consignor" message rather than another tenant's data.

---

## 1. Dashboard (`/`) — controlled by the **Date Range filter**

| Element | Type | Represents | Drill-down |
|---|---|---|---|
| Total Trips | KPI | Trips departing in the selected range | → trips list |
| Active Drivers | KPI | Distinct drivers who ran a trip in range | → drivers list (→ driver page) |
| Vehicles | KPI | Distinct vehicles that ran a trip in range | → vehicles list (→ vehicle page) |
| Total Distance | KPI | Sum of trip km in range | → longest hauls first |
| Avg Speed | KPI | Mean of per-trip average speed | → fastest trips first |
| ETA Success Rate | KPI | Share of trips arriving by ETA | → trips that missed ETA |
| Daily Trip Trend | Area chart | Trips per day across the range | (whole chart filtered) |
| ETA Success Rate Trend | Area chart | Daily ETA success % across the range | (whole chart filtered) |
| Top Drivers | Table | Best drivers by trips in range (rows → driver page) | rows clickable |

*All Dashboard figures are served from a server-side TTL cache (10 min) keyed by range + consignor, and the page auto-refreshes so the numbers stay current on huge data.*

## 2. Analytics · Executive Overview (`/analytics`) — **Analytics Filter Bar**

*Every KPI below drills — the primary cards and the secondary strip alike.*

| Element | Type | Represents |
|---|---|---|
| Total Trips | KPI | Trips in the filtered window |
| On-time Delivery | KPI | Share of delivered trips arriving by ETA |
| Avg Transit / Median transit | KPI | Door-to-door transit time (dispatch → arrival) |
| Total Distance | KPI | Sum of filtered trip distances |
| Active Transporters / Unique Vehicles | KPI | Distinct carriers / vehicles in window |
| Avg Detention | KPI | Average detained time (loading/unloading waits) |
| Speed Alerts / Trip | KPI | Speed-limit violations per trip |
| *Secondary strip*: Median transit, Delay-when-late, Plant vivo, Dispatch lead, GPS uptime, Market share | KPI | (each with its own eye explainer) |
| Daily Dispatch Volume | Dual-axis (area + 7-day avg) | Trips leaving the plant per day |
| OTD vs Target | Gauge | On-time delivery vs the 95% target |
| Transit Time vs On-time Performance | Dual-axis | Transit hours vs OTD % over time |
| Delivery Status Split | Donut | On-time vs delayed share |
| Top 10 Destinations | Horizontal bar (coloured by OTD) | Busiest destinations |
| Volume Share — Top 10 Transporters | Donut | Carrier concentration |
| Trip Lifecycle Funnel | Funnel | Trips recording each milestone |

## 3. Analytics · other pages — all **Analytics Filter Bar**

| Page | Charts |
|---|---|
| **Time & Trends** (`/analytics/trends`) | On-time Delivery % Trend · Transit & Detention Hours · Dispatch Lead Time · Distance Covered · Speed Violations |
| **Transporters** (`/analytics/transporters`) | League Table · Best/Worst OTD % · Risk Map · Head-to-head Radar · Transit Time Spread (box plot) |
| **Routes & Lanes** (`/analytics/lanes`) | Lane Performance · Distance vs Transit Time (scatter) · Slowest Corridors · Most Behind/Ahead of Plan · Lane Volume Treemap |
| **Geo Map** (`/analytics/geo`) | Destination bubble map · Destination Detail · Not-Geolocated list |
| **Heatmaps** (`/analytics/heatmaps`) | Departure Rhythm (Weekday × Hour) · Top Transporters × Month · Top Destinations × Month · Correlation Matrix |
| **Fleet & Vehicles** (`/analytics/fleet`) | Own vs Market · Trips by Vehicle Category · GPS Device/Tag Type · Asset Make Performance · Top Speed-violating Vehicles · Low GPS-uptime Vehicles · GPS Uptime Distribution |
| **Distributions** (`/analytics/distributions`) | Histogram · Cumulative Distribution (ECDF) · Automated Anomaly Detection |
| **Data Explorer** (`/analytics/explorer`) | Filtered raw records table |

*Each chart carries its own one-line "explain" caption describing how to read it.*

*Fleet's Own-vs-Market tiles and Distributions' stats row are KPIs too: each opens the
trips behind it, narrowed to that class or metric.*

## 4. Waypoint Analysis (`/tta-waypoints`)

Waypoint stats are **accumulated behaviour patterns** (built from all GPS ever seen), so this
page is scoped by **search + sort**, not a date range — the pattern is inherently all-time.

| Element | Type | Represents | Drill-down |
|---|---|---|---|
| Waypoints Registered / Stop Events / Total Standstill / Longest Stop / Worst Waypoint | KPI | Network-wide accumulated pattern (each has an eye explainer) | 🔎 → the registry, ranked by that measure *(fleet-wide: unavailable under a consignor scope)* |
| Waypoint Registry | Table | Every waypoint + its pattern (row → full report) | rows clickable |
| **Per-waypoint report** → *Trips / vehicles* count | KPI | Vehicles caught at this waypoint (detained vs passed) | 🔎 **click → drawer** listing each vehicle, row → its trip |
| Standstill-by-hour / by-day-of-week fingerprints | Bar | When the waypoint stalls trucks | — |
| In-Plant Delay Analysis | Collapsible | Verdict headline always visible; KPIs, station leaderboard & AI insight fold under a dropdown | 🔎 each KPI → the station leaderboard behind it |

## Geofence KPIs (`GET /api/v1/geofences/kpis`)

Deliberately **not** on the Analytics board: a fence metric exists only for a
trip whose node has an authored boundary and whose GPS survived the retention
window, so beside the fleet-wide tiles these would read as fleet facts. They
carry `coverage_pct` on every value instead. See **[GEOFENCE.md](GEOFENCE.md)**.

| KPI | What it measures | Drill |
|---|---|---|
| Avg origin detention | Gate-out to the confirmed exit from the origin fence — the window plant VIVO stops at and transit does not start until after | 🔎 `fence.origin_detention_avg_min` |
| Origin detention rate | Share over the 4 h free time | 🔎 `fence.origin_detention_rate_pct` |
| Origin re-entry rate | Left the plant and came back — rejected loads, weighbridge returns | 🔎 `fence.origin_reentry_rate_pct` |
| Avg destination arrival lag | How long the truck was at the consignee before the arrival was stamped — queue plus stamp lateness | 🔎 `fence.dest_arrival_lag_avg_min` |
| Avg true destination detention | Fence entry to fence exit, against the declared `i_detention_min` which starts only at ATA | 🔎 `fence.dest_dwell_avg_min` |
| **Avg true line-haul time** | Transit with facility time removed at **both** ends — the only fair basis for comparing lanes and carriers | 🔎 `fence.line_haul_avg_min` |
| Gate-out stamp drift | Signed gap between `dt_trip_start` and the real crossing — says which stamps can be trusted | 🔎 `fence.start_drift_avg_min` |

A fence in the wrong place returns zeroes, not errors. Run
`GET /api/v1/geofences/{id}/validate` before publishing anything built on one.

---

---

## Backend & MCP

- All figures are served by the FastAPI backend, documented in **Swagger at `/docs`**.
- Every KPI's drill-down is a public endpoint — `GET /api/v1/drilldown/catalog` lists them all.
  See **[DRILLDOWN_API.md](DRILLDOWN_API.md)** for the contract other dashboards consume.
- The full API (fleet dashboard, drivers, vehicles, trips, routes, TTA trip/GPS suite, TTA analytics
  dashboard, consignors/consignees, locations, sync status) is exposed as **MCP tools** in
  `MCP/smart-truck-servers/backend_server.py` for the chatbot's MCP client. Date-filtered dashboard
  tools accept `date_from`/`date_to`.
