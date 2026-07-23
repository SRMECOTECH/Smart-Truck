# Charts, KPIs & Filters Reference

A map of every chart and KPI on the core surfaces — what each one represents, and
which **filter** controls it. Two filter systems drive the app:

| Filter system | Where it lives | What it controls | Default |
|---|---|---|---|
| **Date Range filter** (calendar + `7D / 30D / 90D / All` presets) | Top of the **Dashboard** (`/`) | Every KPI, trend chart, top-drivers table and drill-down on the Dashboard | **Last 7 days** (rolling), remembered in the browser, auto-refreshes every 5 min |
| **Analytics Filter Bar** (Date range + Transporter + Destination + Vehicle + Own/Market + Consignor) | Top of the **Analytics** suite (`/analytics/*`) | **Every** KPI, chart, table, heatmap and map on **all 9 analytics pages** | No date bound (all data); pick a range to scope |

**Consignor scope** (the `/consignor/:id` URL prefix) additionally scopes every figure everywhere, transparently.

Two conventions apply to every KPI/count on these surfaces:

- 👁 **Eye button** — beside each KPI; hover/click to see *what the KPI means and exactly how it's calculated*.
- 🔎 **Drill-down** — a KPI/count that represents a set of entities is **clickable** and opens a **left half-screen drawer** listing the actual rows (trucks, drivers, trips…), each linking to its detail page. Scalar metrics (%, hours, km, speed) get the eye explainer only.

---

## 1. Dashboard (`/`) — controlled by the **Date Range filter**

| Element | Type | Represents | Drill-down |
|---|---|---|---|
| Total Trips | KPI | Trips departing in the selected range | → trips list |
| Active Drivers | KPI | Distinct drivers who ran a trip in range | → drivers list (→ driver page) |
| Vehicles | KPI | Distinct vehicles that ran a trip in range | → vehicles list (→ vehicle page) |
| Total Distance | KPI | Sum of trip km in range | — (scalar) |
| Avg Speed | KPI | Mean of per-trip average speed | — (scalar) |
| ETA Success Rate | KPI | Share of trips arriving by ETA | — (scalar) |
| Daily Trip Trend | Area chart | Trips per day across the range | (whole chart filtered) |
| ETA Success Rate Trend | Area chart | Daily ETA success % across the range | (whole chart filtered) |
| Top Drivers | Table | Best drivers by trips in range (rows → driver page) | rows clickable |

*All Dashboard figures are served from a server-side TTL cache (10 min) keyed by range + consignor, and the page auto-refreshes so the numbers stay current on huge data.*

## 2. Analytics · Executive Overview (`/analytics`) — **Analytics Filter Bar**

| Element | Type | Represents |
|---|---|---|
| Total Trips *(drill-down → trips)* | KPI | Trips in the filtered window |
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

## 4. Waypoint Analysis (`/tta-waypoints`)

Waypoint stats are **accumulated behaviour patterns** (built from all GPS ever seen), so this
page is scoped by **search + sort**, not a date range — the pattern is inherently all-time.

| Element | Type | Represents | Drill-down |
|---|---|---|---|
| Waypoints Registered / Stop Events / Total Standstill / Longest Stop / Worst Waypoint | KPI | Network-wide accumulated pattern (each has an eye explainer) | — |
| Waypoint Registry | Table | Every waypoint + its pattern (row → full report) | rows clickable |
| **Per-waypoint report** → *Trips / vehicles* count | KPI | Vehicles caught at this waypoint (detained vs passed) | 🔎 **click → drawer** listing each vehicle, row → its trip |
| Standstill-by-hour / by-day-of-week fingerprints | Bar | When the waypoint stalls trucks | — |
| In-Plant Delay Analysis | Collapsible | Verdict headline always visible; KPIs, station leaderboard & AI insight fold under a dropdown | — |

---

## Backend & MCP

- All figures are served by the FastAPI backend, documented in **Swagger at `/docs`**.
- The full API (fleet dashboard, drivers, vehicles, trips, routes, TTA trip/GPS suite, TTA analytics
  dashboard, consignors/consignees, locations, sync status) is exposed as **MCP tools** in
  `MCP/smart-truck-servers/backend_server.py` for the chatbot's MCP client. Date-filtered dashboard
  tools accept `date_from`/`date_to`.
