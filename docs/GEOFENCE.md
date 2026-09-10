# Geofences and the metrics derived from them

## The problem this solves

The TTA feed gives a trip timeline made of stamps, not events:

| Stamp | Meaning |
|---|---|
| `dt_booking` | vehicle entry into the plant/works (gate-in) |
| `dt_trip_start` | vehicle exit from the plant/works (gate-out) |
| `dt_trip_ata` | arrival at destination |
| `dt_ata_out` | release from destination |
| `dt_trip_end` | administrative closure — **not** an arrival |

After gate-out the truck has not actually left the origin. It still has to
clear the origin's geofenced area — plant plus yards, sometimes the whole city.
That window is **Origin Detention**, and nothing measured it before, because the
feed carries **56 keys and not one coordinate**. Origin and destination are name
strings.

Two adjacent metrics already exist and are easy to confuse with this one
(verified on the live DB, 2026-08-28):

| Existing column | What it actually equals | Match rate |
|---|---|---|
| `tta_trip_metrics.i_plant_vivo_min` | `dt_booking → dt_trip_start` | 2,661 / 2,661 |
| `tta_trip_metrics.i_detention_min` | `dt_trip_ata → dt_ata_out` — **destination** detention | 4,077 / 4,077 |

Origin Detention begins exactly where plant VIVO ends. It is a third window, not
a restatement of either.

## The data model

Three tables, all in `migrations/schema_geofence.sql`.

**`geofences`** — the master. One active fence per `(consignor, node, role)`.
`i_cnr_id = 0` means shared, following the summary-table convention.
`g_boundary` is a `POLYGON NOT NULL SRID 4326`; a circle fence is buffered into
its polygon at write time so the detector has one geometry column and one code
path. `d_min_lat` / `d_max_lat` / `d_min_long` / `d_max_long` are the bounding
box, maintained on write.

**`tta_trip_fence_visits`** — one row per confirmed stay inside a fence.
`i_visit_seq > 1` is a re-entry. `b_entry_open` / `b_exit_open` mark a stay the
trail did not fully contain; its dwell is a lower bound and must not be averaged
as if complete. `i_fence_id` is deliberately **not** a foreign key, so
re-authoring a boundary cannot erase the crossing history that justified the
correction — `DELETE /geofences/{id}` deactivates rather than deletes.

**`tta_trip_fence_metrics`** — 1:1 with the trip, the durable answers. Its own
table rather than more columns on `tta_trips`, mirroring the split the schema
already uses: `tta_trips` is the raw feed shape, `tta_trip_metrics` is the
provider's numbers, this is ours.

## The metrics

```
Origin Detention  = first CONFIRMED exit from the origin fence at/after dt_trip_start
                    - dt_trip_start
Arrival lag       = dt_trip_ata - confirmed destination fence entry
True detention    = destination fence exit - destination fence entry
Post-release      = destination fence exit - dt_ata_out
True line-haul    = destination fence entry - origin fence exit
Stamp drift       = dt_trip_start - nearest confirmed origin crossing (signed)
```

**Zero and NULL mean different things, and the difference is load-bearing.**
Origin Detention is `0` when the truck was verifiably outside the fence at
gate-out — a real measurement, it left immediately. It is `NULL` when the truck
was never observed leaving. `AVG()` skips NULL but is poisoned by a fabricated
zero; `trip_metrics.py` and `null_derived_metrics_without_arrival.sql` make the
same distinction for the same reason.

The headline value is **True Line-Haul Time**: transit with the facility time at
both ends removed. Declared transit (`dt_trip_start → dt_trip_ata`) contains
plant and consignee time, which is why it cannot fairly compare lanes or
carriers. Measured on real trips:

| Trip | Lane | True line-haul | Declared transit | Facility time |
|---|---|---|---|---|
| 29168028 | INDORE | 8,417 min | 11,153 min | **2,736 min (45.6 h)** |
| 29203702 | JAIPUR | 7,429 min | 9,596 min | **2,167 min (36.1 h)** |
| 29207185 | PALWAL | 10,400 min | 10,453 min | 53 min |

This is the decomposition blocker B6 of KPI 1 asks for in
`docs/KPI_FEASIBILITY.md` — though not the one B6 describes. B6 names plant VIVO
and detention as the components inside TAT; measured as exact identities they
are the windows on *either side* of it (`i_plant_vivo_min` ends at
`dt_trip_start`, `i_detention_min` starts at `dt_trip_ata`). The facility time
genuinely inside `dt_trip_start → dt_trip_ata` is origin detention plus
destination arrival lag, which nothing exposed before. The split is exact by
construction:

```
declared transit − true line-haul  ==  origin detention + destination arrival lag
```

Both sides average 187 min across all 19 trips where the four values are known
(2026-08-28).

## Two things that will bite you

### 1. SRID 4326 axis order

On MySQL 8 the two ways of making a point **disagree**:

```sql
ST_GeomFromText('POINT(22.78 86.21)', 4326)   -- lat 22.78, lng 86.21
POINT(22.78, 86.21)                           -- lng 22.78, lat 86.21
```

Verified: `ST_Latitude(ST_SRID(POINT(22.78, 86.21), 4326))` returns `86.21`.

Both forms are used **on purpose**. Authoring goes through `ST_GeomFromText`
because WKT is what humans and GeoJSON hand us. The per-ping hot path uses the
constructor, because building and re-parsing a WKT string for every one of
~2,000 pings per trip dominated the detector. So:

| Use | Form | Order |
|---|---|---|
| Stored boundary, authoring | `ST_GeomFromText(..., 4326)` | **lat lng** |
| Per-ping hot path | `ST_SRID(POINT(d_long, d_lat), 4326)` | **lng lat** |
| GeoJSON in/out (RFC 7946) | `[lng, lat]` — swapped in `_ring_from_geojson` | **lng lat** |

All three live in `geofence.py` (`wkt_point`, `wkt_polygon`, `PING_POINT_SQL`)
and `geofence_import.py`, and nowhere else.
`test_geofence.py::test_ping_point_sql_matches_wkt` asserts the two SQL forms
agree ping-for-ping on real data.

**The failure mode is silent and total.** Get it wrong and every ping reads as
outside every fence: Origin Detention reports 0 across the fleet, and nothing
raises.

What MySQL 8.0.45 does and does not implement for geographic SRS (measured):

| | |
|---|---|
| `ST_Contains(polygon, point)` | works |
| `ST_Distance(point, polygon)` | works, returns **metres** — this is the hysteresis check |
| `ST_Buffer(point, metres)` | works — this is how a circle becomes a polygon |
| `ST_Buffer(polygon, ...)` | **ERROR 3618, not implemented** |
| `ST_Centroid(polygon)` | **ERROR 3618** — centroid is computed in Python |

### 2. A wrong fence does not fail, it lies

Taking "the first ping outside the geofence" literally is not safe. Against
500 m destination circles the undebounced version gave a median arrival lag of
1 minute and a **p90 of 2,115 minutes** — one stray fix near the boundary.

So a crossing only counts once corroborated:

| Constant | Default | Meaning |
|---|---|---|
| `ENTRY_CONFIRM_MIN` | 5 min | inside this long before an arrival is real |
| `EXIT_CONFIRM_MIN` | 15 min | outside this long before a departure is real |
| `EXIT_HYSTERESIS_M` | 250 m | **or** this far past the boundary |
| `MAX_PING_GAP_MIN` | 15 min | silence is not evidence — gaps are capped before counting |

Departure needs **either** condition, not both: requiring both would leave a
truck 3 km away after 4 minutes "still inside". Entry is time-only, because
`ST_Distance` returns 0 for every point inside a polygon so "how deep inside" is
not available.

Confirmation decides **whether** a crossing was real, never **when**. The exit
is stamped at the first ping observed outside — the plain reading of the metric.

## The value is set by the fence, not the formula

First ping after `dt_trip_start` beyond radius R of the Jamshedpur anchor, over
the 62 trips that still have pings:

| R | computable | median | p90 | max |
|---|---|---|---|---|
| 500 m | 62/62 | 1 min | 24 | 1,294 |
| 2 km | 62/62 | 2 min | 30 | 1,294 |
| 5 km | 62/62 | 45 min | 1,033 | 7,804 |
| 25 km | 61/62 | 1,295 min | 4,047 | 15,085 |

Three orders of magnitude, same formula. **Always validate a fence before
trusting a KPI built on it:**

```
GET /api/v1/geofences/{id}/validate
```

It reports what share of that node's pings fall inside, how many of its trips
ever enter, and which named waypoints from `tta_waypoints` land inside. For a
plant you should recognise gates, weighbridges and yards in that list.

Derived fences are the untrusted fallback. `gps_facility_anchors` learns a
destination from the median of each trip's *last* ping, and because pings are
purged, truncated trails collapse that median back onto the origin — RUDRAPUR
(27 trips of support) learned a position 1.6 km from the Jamshedpur plant,
HYDERABAD 1.4 km, BIDADI 0.1 km. `derive_from_anchors` refuses those and reports
them in `skipped_detail`, which is the queue of nodes needing a real boundary.

## Retention: this is forward-only

`GPS_RETENTION_DAYS = 10`. **5,820 of 5,882 trips have already lost their
pings**; 4,258 permanently. A ping-derived metric has exactly one chance to be
computed, so:

- derivation runs **inside the sync** (`tta_api_sync.run_sync`), not on its own
  cadence — that separation is how stop-event extraction lost 4,258 trips
- the purge **refuses** to delete pings for a trip with no
  `tta_trip_fence_metrics` row

The guard checks that a row **exists**, not that a metric is non-null.
Derivation writes a row for every trip it processes, including the ones it
cannot answer (`no_fence`, `no_gps`). Requiring a value instead would let a trip
whose node has no fence block its own pings forever and fill the disk — trading
a data-loss bug for an outage.

Watch `trips_blocked_from_purge` in `maintenance status`. It should be 0;
anything else means derivation is behind, not that the purge is broken.
`--ignore-fence-guard` is the deliberate override, and the data it drops is
unrecoverable.

## API

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/geofences` | list fences (scoped; shared + own) |
| `GET /api/v1/geofences/kpis` | the KPI block, with `coverage_pct` on every value |
| `GET /api/v1/geofences/{id}` | one fence, boundary WKT included (lat lng) |
| `GET /api/v1/geofences/{id}/validate` | **run this before trusting a fence** |
| `POST /api/v1/geofences` | author one fence (ring, or centre + radius) |
| `POST /api/v1/geofences/import` | GeoJSON FeatureCollection, or CSV rows |
| `POST /api/v1/geofences/derive` | fill gaps from GPS-learned anchors |
| `POST /api/v1/geofences/recompute` | re-derive metrics for trips that still have pings |
| `DELETE /api/v1/geofences/{id}` | deactivate (never deletes) |

Import formats:

```jsonc
// GeoJSON — positions are [lng, lat] per RFC 7946, swapped on the way in
{"geojson": {"type": "FeatureCollection", "features": [
  {"type": "Feature",
   "properties": {"node_name": "JAMSHEDPUR", "role": "origin"},
   "geometry": {"type": "Polygon", "coordinates": [[[86.19, 22.77], ...]]}}
]}}

// CSV rows — `wkt` must already be "lat lng"; it is NOT swapped
{"rows": [
  {"node_name": "GAMHARIA", "role": "destination",
   "centre_lat": 22.8019, "centre_long": 86.1270, "radius_m": 1200}
]}
```

## KPIs and drill-downs

`GET /api/v1/geofences/kpis` returns the block; every value is drillable as
`fence.<key>` through `/api/v1/drilldown/`:

| Drill key | Exception rows |
|---|---|
| `fence.origin_detention_avg_min` | over the 4 h free time |
| `fence.origin_detention_rate_pct` | over the 4 h free time |
| `fence.origin_reentry_rate_pct` | returned to the plant |
| `fence.dest_arrival_lag_avg_min` | arrived over an hour before the stamp |
| `fence.dest_dwell_avg_min` | over 4 h on site |
| `fence.line_haul_avg_min` | declared transit inflated >20% by facility time |
| `fence.start_drift_avg_min` | stamp off by over an hour |

The drill's `total` is the KPI's own denominator — trips derivation actually
resolved (`s_status IN ('ok','partial')`), never every trip in the window.

These are **not** on the Analytics board on purpose. The population is
different: a fence metric exists only where a fence is authored and the pings
survived. Next to the fleet-wide tiles they would read as fleet facts, so they
live on their own surface with coverage attached.

## Operating it

```bash
# 1. import the real boundaries (or derive placeholders)
curl -X POST localhost:8000/api/v1/geofences/import -d @fences.geojson

# 2. check each one before trusting it
curl localhost:8000/api/v1/geofences/115/validate

# 3. process the backlog that still has pings
python scripts/backfill_fence_metrics.py --status
python scripts/backfill_fence_metrics.py             # pending only
python scripts/backfill_fence_metrics.py --all       # after a fence correction

# 4. confirm the purge is not being held up
python -m backend.app.services.db_maintenance status
```

From then on the sync derives metrics for every batch it fetches, and there is
nothing to schedule.

## Where the code lives

| File | Role |
|---|---|
| `migrations/schema_geofence.sql` | the three tables |
| `backend/app/services/geofence.py` | detection, metrics, KPI block, the axis-order chokepoints |
| `backend/app/services/geofence_import.py` | import / derive / validate |
| `backend/app/api/geofences.py` | the endpoints |
| `backend/app/services/tta_api_sync.py` | derives metrics per batch, while the pings exist |
| `backend/app/services/db_maintenance.py` | the purge guard |
| `backend/app/services/tta_plant_delay.py` | prefers the real fence over its 25 km radius |
| `backend/app/services/drilldown_catalog.py` | the `fence.*` specs |
| `scripts/backfill_fence_metrics.py` | backlog and repair |
| `backend/app/tests/test_geofence.py` | axis order and debounce |
