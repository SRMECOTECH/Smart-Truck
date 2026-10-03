# Smart-Truck — Database Schema

> Generated from [`migrations/schema.sql`](../migrations/schema.sql) and
> [`migrations/schema_tta.sql`](../migrations/schema_tta.sql). MySQL 8.0, database `smart_truck`.
>
> The Mermaid diagrams below render automatically in GitHub, VS Code (Markdown preview),
> and most Markdown viewers. `PK` = primary key, `FK` = foreign key.
>
> **Static exports** (for slides, Slack, or viewers that don't render Mermaid) live in
> [`docs/schema/`](schema/) — vector `.svg` and 2× `.png` per diagram, regenerated from the
> `.mmd` sources with `mermaid-cli` (see [Regenerating](#regenerating-the-images)).

| Diagram | Vector | Raster |
|---------|--------|--------|
| Family A — star schema | [family_a.svg](schema/family_a.svg) | [family_a.png](schema/family_a.png) |
| Family A — derived tables | [family_a_derived.svg](schema/family_a_derived.svg) | [family_a_derived.png](schema/family_a_derived.png) |
| Family B — TTA feed | [family_b.svg](schema/family_b.svg) | [family_b.png](schema/family_b.png) |
| Family B — aggregates | [family_b_aggregates.svg](schema/family_b_aggregates.svg) | [family_b_aggregates.png](schema/family_b_aggregates.png) |

The database is **two loosely-coupled schema families** that share the same `smart_truck`
database but were built for different data sources:

| Family | Source | Trip grain | Diagram |
|--------|--------|-----------|---------|
| **A. CSV / ML star schema** | bulk `trip_data.csv` (7.4M rows) + waypoint Excel | `trips.id` | [Diagram A](#diagram-a--csv--ml-star-schema) |
| **B. TTA live feed schema** | eTrans TTA API (per-trip + GPS pings) | `tta_trips.i_trip_no` | [Diagram B](#diagram-b--tta-live-feed-schema) |

They connect only *logically*: both carry a **consignor id** (`trips.cnr_id` ≈
`tta_trips.i_cnr_id` → `consignors.i_cnr_id`). There is no hard FK between the families.

---

## Diagram A — CSV / ML star schema

Classic **star schema**: one central fact table (`trips`) surrounded by dimension tables,
plus ML/operational tables and pre-aggregated summaries.

```mermaid
erDiagram
    drivers   |o--o{ trips : "drives"
    vehicles  |o--o{ trips : "carries"
    locations |o--o{ trips : "origin"
    locations |o--o{ trips : "destination"
    customers |o--o{ trips : "books"

    vehicles |o--o{ waypoints : "device on"
    trips    |o--o{ waypoints : "GPS pings"

    ml_models ||--o{ predictions : "produces"
    trips     |o--o{ predictions : "scored"
    drivers   |o--o{ predictions : "about"

    trips    |o--o{ alerts : "raises"
    drivers  |o--o{ alerts : "about"
    vehicles |o--o{ alerts : "about"

    drivers   ||--o| driver_summary   : "rolls up"
    vehicles  ||--o| vehicle_summary  : "rolls up"
    customers ||--o| customer_summary : "rolls up"

    drivers {
        int id PK
        varchar name
        varchar mobile1
        varchar mobile2
    }
    vehicles {
        int id PK
        varchar asset_id UK
        varchar asset_type
        varchar trailer_type
    }
    locations {
        int id PK
        varchar name UK
    }
    customers {
        int id PK
        varchar cne_name
        int cne_id
        varchar cust_login_id UK
    }
    trips {
        int id PK
        varchar dispatch_entry_no UK
        int driver_id FK
        int vehicle_id FK
        int origin_id FK
        int destination_id FK
        int customer_id FK
        datetime trip_start
        datetime trip_end
        datetime trip_eta
        datetime ata_in
        datetime ata_out
        decimal trip_km
        decimal trip_duration_minutes
        tinyint eta_met
        decimal eta_delay_minutes
        decimal avg_speed_kmph
        varchar trip_status
        int cnr_id
    }
    waypoints {
        bigint id PK
        int vehicle_id FK
        int trip_id FK
        decimal latitude
        decimal longitude
        decimal speed_kmph
        varchar status
        datetime recorded_at
    }
    ml_models {
        int id PK
        varchar model_name
        int version
        varchar model_type
        json metrics
        json feature_columns
        tinyint is_active
    }
    predictions {
        bigint id PK
        int model_id FK
        int trip_id FK
        int driver_id FK
        json input_features
        decimal predicted_value
        varchar prediction_type
        decimal actual_value
    }
    alerts {
        int id PK
        varchar alert_type
        varchar severity
        int trip_id FK
        int driver_id FK
        int vehicle_id FK
        varchar title
        tinyint is_acknowledged
    }
    driver_summary {
        int driver_id PK
        varchar driver_name
        int total_trips
        decimal eta_success_rate
        decimal avg_duration_min
        decimal avg_speed_kmph
    }
    vehicle_summary {
        int vehicle_id PK
        varchar asset_id
        int total_trips
        decimal avg_speed_kmph
        decimal eta_success_rate
    }
    customer_summary {
        int customer_id PK
        varchar customer_name
        int total_trips
        int unique_routes
        varchar top_destination
    }
```

### Standalone tables in family A (no hard FK — derived or operational)

These have **no foreign keys**; they are rebuilt by the ETL from `trips`, or serve operations:

```mermaid
erDiagram
    route_summary {
        int id PK
        varchar origin
        varchar destination
        int trip_count
        decimal avg_duration_min
        decimal eta_success_rate
    }
    route_time_patterns {
        int id PK
        varchar origin
        varchar destination
        tinyint hour_of_day
        tinyint day_of_week
        decimal avg_duration
        int trip_count
    }
    daily_fleet_stats {
        date stat_date PK
        int total_trips
        decimal total_distance_km
        decimal eta_success_rate
        int active_drivers
    }
    file_uploads {
        int id PK
        varchar original_filename
        varchar upload_type
        varchar status
        int total_records
        int records_processed
    }
```

> `route_summary` is keyed by `(origin, destination)` **strings**, not location IDs — a
> deliberate denormalization so the ETL can build it in one pass without ID lookups.

---

## Diagram B — TTA live feed schema

The TTA feed keeps **raw provider column names** (`i_`, `s_`, `dt_`, `d_` prefixes = int,
string, datetime, decimal). `tta_trips` is the fact; `tta_trip_gps` is the high-volume
ping stream; the `gps_*` tables are pre-aggregated rollups of that stream.

```mermaid
erDiagram
    consignors    |o--o{ tta_trips : "owns"
    tta_trips     ||--o| tta_trip_metrics : "1:1 analytics"
    tta_trips     ||--o{ tta_trip_gps : "GPS pings"
    tta_waypoints ||--o| tta_waypoint_stats : "1:1 behaviour"

    consignors {
        int i_cnr_id PK
        varchar s_cnr_name
    }
    tta_trips {
        bigint i_trip_no PK
        int i_cnr_id FK
        varchar s_cnr_name
        varchar s_asset_id
        varchar s_device_id
        varchar s_org_node_name
        varchar s_dest_node_name
        datetime dt_booking
        datetime dt_trip_start
        datetime dt_trip_eta
        datetime dt_trip_ata
        datetime dt_trip_end
        varchar s_driver_name
        varchar c_trip_status
        int i_gps_ping_count
    }
    tta_trip_metrics {
        bigint i_trip_no PK
        datetime dt_ata_out
        int i_transit_time_min
        int i_detention_min
        int i_moving_time_min
        int i_stoppage_time_min
        decimal d_distance_travelled_km
        int i_speed_violation
        decimal d_uptime_pct
        json raw_json
    }
    tta_trip_gps {
        bigint id PK
        bigint i_trip_no FK
        varchar s_asset_id
        datetime dt_message
        decimal d_lat
        decimal d_long
        smallint i_speed
        varchar s_wpnt1
        varchar s_wpnt1_st_abbr
        bigint i_cdist
        tinyint is_moving
        smallint i_status_speed_kmph
    }
    tta_waypoints {
        int id PK
        varchar s_wpnt UK
        varchar s_state
        decimal d_lat
        decimal d_long
        datetime first_seen
        datetime last_seen
    }
    tta_waypoint_stats {
        int waypoint_id PK
        int total_trips
        int total_pings
        decimal moving_min
        decimal stopped_min
        int stop_events
        json hour_profile
        json dow_profile
    }
```

### Network-analytics aggregates (pre-computed rollups of `tta_trip_gps`)

No FKs — rebuilt on a schedule by `refresh_network_aggregates`. Convention: **`cnr_id = 0`**
is the "all consignors" rollup row; `cnr_id > 0` is that consignor's slice (logical link to
`consignors.i_cnr_id`). `app_settings` holds UI-editable config (e.g. the cost model).

```mermaid
erDiagram
    gps_waypoint_agg {
        int cnr_id PK
        varchar waypoint PK
        varchar state
        int trips
        bigint pings
        decimal stopped_hours
        decimal moving_hours
    }
    gps_network_kpi {
        int cnr_id PK
        int waypoints
        int states
        int trips
        int vehicles
        bigint pings
    }
    gps_grid_agg {
        int cnr_id PK
        varchar mode PK
        decimal lat PK
        decimal lng PK
        bigint weight
    }
    gps_waypoint_hour_agg {
        int cnr_id PK
        varchar waypoint PK
        tinyint hour PK
        int stopped_min
    }
    gps_state_agg {
        int cnr_id PK
        varchar state PK
        int trips
        bigint pings
        decimal moving_hours
        decimal stopped_hours
    }
    app_settings {
        varchar s_key PK
        json s_value
    }
```

---

## Table catalog (all 25 tables)

| # | Table | Family | Role | Key relationships |
|---|-------|--------|------|-------------------|
| 1 | `drivers` | A | Dimension | ← trips, predictions, alerts, driver_summary |
| 2 | `vehicles` | A | Dimension | ← trips, waypoints, alerts, vehicle_summary |
| 3 | `locations` | A | Dimension | ← trips (origin_id, destination_id) |
| 4 | `customers` | A | Dimension | ← trips, customer_summary |
| 5 | `trips` | A | **Fact** | → 5 dimensions; ← waypoints, predictions, alerts |
| 6 | `waypoints` | A | Fact (GPS) | → vehicles, trips |
| 7 | `ml_models` | A | ML registry | ← predictions |
| 8 | `predictions` | A | ML log | → ml_models, trips, drivers |
| 9 | `alerts` | A | Operational | → trips, drivers, vehicles |
| 10 | `file_uploads` | A | Operational | — |
| 11 | `driver_summary` | A | Summary | → drivers (1:1) |
| 12 | `vehicle_summary` | A | Summary | → vehicles (1:1) |
| 13 | `customer_summary` | A | Summary | → customers (1:1) |
| 14 | `route_summary` | A | Summary | keyed by origin/destination strings |
| 15 | `route_time_patterns` | A | Summary | keyed by route + hour + day |
| 16 | `daily_fleet_stats` | A | Summary | keyed by date |
| 17 | `consignors` | B | Dimension | ← tta_trips |
| 18 | `tta_trips` | B | **Fact** | → consignors; ← metrics, gps |
| 19 | `tta_trip_metrics` | B | Fact (1:1) | → tta_trips |
| 20 | `tta_trip_gps` | B | Fact (pings) | → tta_trips |
| 21 | `tta_waypoints` | B | Registry | ← tta_waypoint_stats |
| 22 | `tta_waypoint_stats` | B | Registry (1:1) | → tta_waypoints |
| 23 | `gps_waypoint_agg` | B | Aggregate | logical cnr_id |
| 24 | `gps_network_kpi` | B | Aggregate | logical cnr_id |
| 25 | `gps_grid_agg` / `gps_waypoint_hour_agg` / `gps_state_agg` | B | Aggregate | logical cnr_id |
| — | `app_settings` | B | Config | — |

### Relationship cardinality legend

- `||--o{` — one-to-many, mandatory parent (`NOT NULL` FK, e.g. `tta_trips → tta_trip_gps`)
- `|o--o{` — one-to-many, optional parent (`ON DELETE SET NULL` FK, e.g. `drivers → trips`)
- `||--o|` — one-to-(zero-or-one) (1:1 extension/summary tables)

---

## Trip scope and the local feed (`migrations/add_trip_scope.sql`)

Two eTrans feeds land in the same tables. `tta_trips.s_trip_scope` says which one a
trip came from, so every KPI can filter and compare them. Full treatment of the ETL in
**[the design spec](superpowers/specs/2026-08-29-local-trip-etl-design.md)**.

| Column | Table | Notes |
|---|---|---|
| `s_trip_scope` | `tta_trips` | `VARCHAR(10) NOT NULL DEFAULT 'ZONAL'`, indexed (`idx_tta_trips_scope`). The default is what stamped the 5,882 pre-existing rows without a backfill. |
| `s_load_plant`, `s_load_plant_code` | `tta_trips` | Loading plant, split out of the feed's `Name ( CODE )` string. Local only. |
| `s_dest_node_code`, `s_cne_code` | `tta_trips` | Destination and consignee codes, split off the same way. |
| `i_ext_geo_id` | `tta_trips` | eTrans's own geofence id. **Does not join to `geofences.i_fence_id`** — it is an upstream identifier in a different namespace (verified: 0/8 match). |
| `s_ship_to_address` | `tta_trip_metrics` | Free-text delivery address. Local only. |
| `s_trip_scope` | `tta_sync_runs` | `VARCHAR(10) NOT NULL DEFAULT 'ZONAL'`. Both feeds write run rows here; without this the ETL screen cannot tell them apart. Added by tolerated `ALTER` in `tta_api_sync._bootstrap_runs`, not by a migration file, because that table's DDL lives inline. |

**Why the codes are split at ingest.** The local feed sends `transporter`, `consignee`,
`destination` and `load_plant` as `Name ( CODE )`. Storing them raw would fork every lane
in two — `CRM BARA` from the zonal feed and `CRM BARA ( C036 )` from local would never
group together. All 7 local destinations observed match an existing zonal
`s_dest_node_name` byte-for-byte once stripped.

**Why a trip number cannot change feed.** `i_trip_no` is a bare primary key shared by both
feeds (zonal ~28.8–29.2M, local ~769k — namespaces do not currently collide). An upsert
across scopes would silently destroy the other feed's row, so `tta_ingestion.ingest_blocks`
refuses it: the block is skipped, counted in `scope_conflicts`, and reported in the run's
error field rather than aborting the window.

---

## Geofence tables (`migrations/schema_geofence.sql`)

The TTA feed carries origin and destination as **names only** — 56 keys, not one
coordinate. These three tables supply the boundary the feed does not, and store
the crossing metrics derived from it. Full treatment in **[GEOFENCE.md](GEOFENCE.md)**.

| Table | Grain | Notes |
|---|---|---|
| `geofences` | one active fence per (consignor, node, role) | `g_boundary POLYGON NOT NULL SRID 4326`; a circle is buffered into its polygon on write so there is one geometry and one code path. `i_cnr_id = 0` = shared. Bounding box maintained on write for the ping prefilter. |
| `tta_trip_fence_visits` | one confirmed stay inside a fence | `i_visit_seq > 1` = a re-entry. `b_entry_open` / `b_exit_open` mark a stay the trail did not fully contain — its dwell is a lower bound. `i_fence_id` is intentionally NOT a foreign key so re-authoring a boundary cannot erase crossing history. |
| `tta_trip_fence_metrics` | 1:1 with `tta_trips` | Origin detention, arrival lag, true detention, line-haul, stamp drift. Written for **every** processed trip including the unanswerable ones (`s_status = 'no_fence'` / `'no_gps'`) — the purge guard keys on the row existing, not on a value. |

**Two traps.** (1) For SRID 4326 `ST_GeomFromText` WKT is `lat lng` but the
`POINT(x,y)` constructor is `lng lat`; both are used deliberately and the wrong
one makes every ping read "outside" with no error. (2) These metrics are
forward-only — `tta_trip_gps` is purged after `GPS_RETENTION_DAYS`, so they are
derived during the sync and the purge refuses to delete pings for a trip that
has not been through derivation.

---

## Regenerating the images

The diagrams are **diagrams-as-code**: edit the `.mmd` source, re-render, commit. No drawing
tool. From the repo root:

```bash
cd docs/schema
for f in family_a family_b family_a_derived family_b_aggregates; do
  npx -y @mermaid-js/mermaid-cli -i "$f.mmd" -o "$f.svg" -c mermaid-config.json -p puppeteer-config.json -b transparent
  npx -y @mermaid-js/mermaid-cli -i "$f.mmd" -o "$f.png" -c mermaid-config.json -p puppeteer-config.json -b white -s 2
done
```

`mermaid-cli` renders through a headless Chromium (downloaded once, then cached). Theme colors
live in `mermaid-config.json`; `puppeteer-config.json` passes `--no-sandbox` for Windows/CI.

---

> **Learning tie-in:** notice families A and B are both *star schemas* — a fact table
> (`trips` / `tta_trips`) ringed by dimensions, with pre-aggregated **summary** tables
> hanging off to make dashboards fast. That repeated pattern is the subject of
> [`learning/LEARNING_GUIDE.md`](../learning/LEARNING_GUIDE.md) Section 4.
