# Drill-Down API

Every KPI in the product can be expanded into the rows behind it. This is served
by a **generic, self-describing API**, so any dashboard — not just this React app
— can offer the same drill-downs without hardcoding a single metric name.

```
GET /api/v1/drilldown/catalog       what is drillable, and how to render it
GET /api/v1/drilldown/{kpi_key}     the rows behind one KPI
```

Interactive reference: **`/docs`** (FastAPI publishes the full schema).

---

## Security — read this first

**This API is unauthenticated.** There is no login, no token and no API key. The
`consignor_id` query parameter is the *only* tenant boundary, and CORS is
`allow_origins=["*"]` ([main.py:64-70](../backend/app/main.py#L64-L70)).

The endpoint returns **row-level operational data** — driver names, vehicle
numbers, routes, timestamps. Anyone who can reach the host can read it. This
matches the posture of every other endpoint in the service (`/tta/dashboard/records`
already serves raw trips today), and the deployment is assumed to be internal /
trusted. If that assumption ever stops holding, this endpoint widens the blast
radius and should be the first thing put behind auth.

What the API *does* guarantee: a caller scoped to a consignor can never widen out
of it. `cnr_id` is taken from the route scope, and a `consignors=` filter passed
alongside an active scope is ignored rather than unioned in
([tta_dashboard.py:40-51](../backend/app/api/tta_dashboard.py#L40-L51)).

---

## 1. The catalog

`GET /api/v1/drilldown/catalog` returns every drillable KPI. Read it once and you
can render a complete drill-down table for any of them.

```jsonc
{ "kpis": [
  { "key": "analytics.otd_pct",
    "title": "On-time Delivery",
    "surface": "analytics",            // analytics | fleet | trip | network
    "source": "tta",                   // which engine answers
    "row_type": "trip",                // what the rows are — see §3
    "served": "api",                   // every catalogued KPI is API-served
    "default_mode": "exceptions",
    "exception_label": "Trips that missed their ETA",
    "all_label": "All trips with a delivery outcome",
    "sort": "delivery_delta_hours", "order": "desc",
    "filters": ["date_from", "date_to", "transporters", "..."],
    "columns": [
      { "key": "trip_id", "label": "Trip", "align": "left",  "type": "string" },
      { "key": "delivery_delta_hours", "label": "Delay (h)", "align": "right", "type": "hours" }
    ],
    "row_link": "/trips/{trip_id}",
    "scoped_available": true,
    "definition": "on_time_deliveries / delivered_trips x 100 …" } ] }
```

Optional filters: `?surface=fleet`, `?source=tta`.

| Field | Why you care |
|---|---|
| `columns` | Render the table straight from this — `type` tells you how to format the cell (`hours`, `km`, `percent`, `datetime`, `int`, `bool`, `number`, `string`). |
| `row_link` | A URL template; substitute `{column}` values to make rows clickable. |
| `filters` | Exactly which query params this KPI accepts. |
| `scoped_available` | `false` means the underlying table has no consignor dimension — a scoped call returns an explained empty result, not rows. |
| `definition` | How the KPI is computed, in words. Some KPIs differ subtly between boards; this says which definition you are looking at. |

## 2. The rows

```
GET /api/v1/drilldown/{kpi_key}
```

`kpi_key` is the canonical `surface.field` key (`analytics.otd_pct`), or a bare
field name when it is unambiguous (`otd_pct`). Ambiguous bare keys return **400**
with the list of candidates rather than guessing — `avg_speed_kmph` means
different things on three boards.

| Param | Meaning |
|---|---|
| *(the KPI's own `filters`)* | Pass the same filters the KPI was computed with — that is what makes the totals reconcile. Multi-values are `\|\|`-separated (names contain commas). |
| `mode` | `exceptions` (default) \| `all` — see §4 |
| `limit` / `offset` | Pagination. `limit` caps at 5000. |
| `sort` / `order` | Override the catalog default. Whitelisted against the KPI's own columns; anything else is a 400. |
| `subject_type` / `subject_id` | Scope to one entity: `driver`, `vehicle`, `route`, `transporter`, `consignee`, `consignor`, `destination`. For `route`, pass `"ORIGIN\|\|DESTINATION"`. |
| `format` | `json` (default) \| `csv` |
| `consignor_id` | Tenant scope. Applies everywhere. |

### Response

```jsonc
{ "kpi_key": "analytics.otd_pct",
  "title": "On-time Delivery",
  "mode": "exceptions",
  "row_type": "trip",
  "total":   1435,   // the set the KPI was computed over — its denominator
  "matched":   74,   // rows after the exception mask (== total when mode=all)
  "returned":  50,   // rows in this page
  "limit": 50, "offset": 0,
  "sort": "delivery_delta_hours", "order": "desc",
  "columns": [ … ], "row_link": "/trips/{trip_id}",
  "exception_label": "Trips that missed their ETA",
  "rows": [ … ],
  "note": null }
```

**`total` is the KPI's denominator, not always the trip count.** For OTD it is
trips *with a recorded delivery outcome*, because the KPI itself ignores the
rest. That is deliberate: `matched / total` is then exactly the KPI's failing
share, so `100 - (74/1435 × 100) = 94.8%` — the number on the tile.

`note` is set when a result is deliberately empty or truncated. Show it; a
withheld drill should explain itself rather than look like "no data".

## 3. What the rows are — `row_type`

A drill does not always go to trips. The catalog says which level you get:

| `row_type` | Rows are | Used for |
|---|---|---|
| `trip` | Individual trips | Most KPIs |
| `entity` | Grouped entities (a carrier, vehicle, driver, destination) | *Counts* — "Active Transporters", "Unique Vehicles". The KPI's value **is** the row count. |
| `aggregate` | The next aggregate down | Raw volumes — "GPS Pings" drills to per-waypoint totals, never to millions of individual pings. |
| `event` | One trip's own GPS trail, stops, corridor visits or plant stations — or one waypoint's visit history | Single-trip and single-waypoint KPIs. **Needs a subject** (below). |

### Event drills need a subject

An `event` spec describes *one* trip's (or waypoint's) own records, so it is
meaningless without saying whose. Pass the subject explicitly:

```
GET /api/v1/drilldown/trip.stops?subject_type=trip&subject_id=28877329
GET /api/v1/drilldown/waypoint.detained?subject_type=waypoint&subject_id=4471
```

Omit it and you get a **400** naming the parameter, not an empty table. These
rows come from the same service calls the trip-analysis and waypoint pages
render, so a drill can never disagree with the page above it.

Tenancy is enforced **per record** here: GPS and analysis tables carry no
consignor column of their own, so the trip's owner is resolved and a mismatch
**404**s rather than returning another tenant's trail.

The 21 event specs cover the trip trail (`trip.gps_pings`, `trip.transit`,
`trip.distance`, `trip.speed`, `trip.moving`, `trip.stoppage`,
`trip.night_driving`, `trip.peak_hour`), its stops (`trip.stops`,
`trip.detention`, `trip.stop_reasons`), speed (`trip.overspeed`), corridor
(`trip.visits`, `trip.crossings`), cost (`trip.cost`), the origin plant
(`trip.plant_stations`, `trip.plant_inside`, `trip.plant_outside`) and one
waypoint's history (`waypoint.visits`, `waypoint.detained`,
`waypoint.rolled_through`).

> **The one drill that is not in the catalog** — the trip *comparison* board
> ranks a caller-supplied selection of up to four trips. `POST /tta/trips/compare`
> already returns exactly those trips, so ranking that response client-side is
> the whole drill; there is no server-side set to expose.

## 4. Exceptions first

For a rate KPI, the interesting rows are the ones that broke it. `mode=exceptions`
(the default) returns that failing subset, worst first:

```
GET /api/v1/drilldown/analytics.otd_pct              → 74 late trips, worst delay first
GET /api/v1/drilldown/analytics.otd_pct?mode=all     → all 1435 trips with an outcome
```

KPIs with no meaningful failing subset (an average transit time) have no
exception mask — there the value is the **ordering**, worst offender on top, and
`default_mode` is `all`.

## 5. Worked example

```bash
BASE=http://localhost:8000/api/v1

# What can I drill into?
curl -s "$BASE/drilldown/catalog" | jq '.kpis[] | {key, title, row_type}'

# Which trips broke on-time delivery in H1?
curl -s "$BASE/drilldown/analytics.otd_pct?date_from=2026-01-01&date_to=2026-06-30"

# …for one carrier only
curl -s "$BASE/drilldown/analytics.otd_pct?subject_type=transporter&subject_id=SUPER%20SONIC%20LOGISTICS"

# Page through the whole set
curl -s "$BASE/drilldown/analytics.trips?limit=100&offset=200"

# Export
curl -s "$BASE/drilldown/analytics.avg_detention_hours?format=csv" -o detention.csv

# Scoped to one consignor
curl -s "$BASE/drilldown/analytics.trips?consignor_id=540"
```

## 6. Reconciliation — the contract that matters

A drill is only useful if it answers the question the tile asked. The rule:
**pass the same filters the KPI endpoint got, and `total` will match its
denominator.** This is enforced by
[test_drilldown.py](../backend/app/tests/test_drilldown.py), which asserts every
catalog entry against its own KPI endpoint.

The subtlety worth knowing: several boards compute the *same-sounding* metric
over different populations, so each has its own catalog entry.

| Surface | Population |
|---|---|
| `analytics.*` | The TTA analytics frame, filtered by the analytics filter bar |
| `trips.*` | `tta_trips`, filtered by the Trips board's `search` + `status` |
| `triplist.*` | `trips` where a start **and** an arrival exist (`/trips/stats`) |
| `entity.*` | The `*_summary` population — `eta_data_status='available' AND trip_duration_minutes > 0` |
| `fleet.*` | The raw `trips` table over a date window |

Picking the wrong one silently answers a different question. Two live examples:

- **Avg Transit** reads ~21.5 h on the Trips board and ~28.3 h on Analytics. The
  Trips board averages force-closed trips as 0-minute transits; the analytics
  engine nulls them ([tta_dashboard.py:145-146](../backend/app/services/tta_dashboard.py#L145-L146)).
- **On-time** differs by ~0.1 pp: Analytics prefers the provider's delivery-status
  text, the Trips board uses the sign of the delivery delta.

Neither is a bug in this API — they are pre-existing definitional differences,
recorded in each entry's `definition` so a consumer can tell which one it has.

## 7. Catalog contents

64 KPIs across six surfaces.

| Prefix | Count | Board |
|---|---|---|
| `analytics.*` / `group.*` | 21 | Analytics suite (`/analytics/*`) |
| `fleet.*` | 6 | Main Dashboard (`/`) |
| `triplist.*` | 6 | Trips list (`/trips`, legacy stack) |
| `trips.*` | 8 | Trips board (`/tta`) |
| `entity.*` | 9 | Driver / vehicle / route detail pages |
| `network.*` | 5 | GPS Network |
| `waypoints.*` | 5 | Waypoint registry — **unscoped only** |
| `hotspots.*` | 4 | Hotspot queue |
