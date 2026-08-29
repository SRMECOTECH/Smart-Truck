# Local Trip ETL — Design

**Date:** 2026-08-29
**Status:** Awaiting review
**Author:** Krishna Manohar (with Claude)

---

## 1. Goal

Ingest **local trips** from eTrans alongside the existing zonal trip feed, and mark every
trip with the scope it came from so dashboards and KPIs can filter and compare
`ZONAL` vs `LOCAL`.

Two halves:

1. Stamp the existing 5,882 `tta_trips` rows as `ZONAL`.
2. Build an ETL for the local feed that lands trips and GPS pings in the same tables,
   so the existing analytics stack picks them up with minimal new machinery.

---

## 2. Scope

**In scope (phase one)**

- New `s_trip_scope` column on `tta_trips`, defaulting existing rows to `ZONAL`.
- Local trip ingestion from `tripDetailsTtaLocalReport`, **closed trips only** (`tripStatus: 'C'`).
- GPS ping ingestion for local trips via the existing per-vehicle waypoint endpoint.
- Additional columns for local-only fields that have no home today.
- A duration parser that understands the local feed's word format.
- `trip_scopes` filter wired through the TTA analytics stack, drill-down catalog and filter bar.

**Out of scope (phase two)**

- Open local trips (`tripStatus: 'O'`). Deferred — see §11.
- A live tracking board fed by `openTripDetailsReport`.
- Backfilling local history beyond whatever window the first backfill run covers.
- Trip-scope cuts on the `gps_*` aggregate tables, the waypoint registry, or hotspots.
  Those are keyed `(cnr_id, …)` and would need new aggregate columns plus a full rebuild.
- The legacy Family-A `trips` table and everything reading it (main Dashboard, `/trips`,
  partner pages, `*_summary`). It has no trip-scope column and per `KPI_FEASIBILITY.md:155-159`
  carries no provider-calculated metrics anyway.

---

## 3. What was verified against the live API and DB

Everything in this section was measured on 2026-08-29, not assumed. It is recorded because
several findings contradict the obvious reading of the payload.

### 3.1 The endpoint

```
POST https://v7.etranssolutions.com:9083/vehicle/track/tripDetailsTtaLocalReport
{"fromDate": "2026-8-28 0:0", "toDate": "2026-8-29 0:0", "tripStatus": "C"}
```

- Returns **529 rows** for that one-day window. `tripStatus: 'O'` returns 4.
- **Zero-padded dates return an identical row count** (`2026-08-28 00:00` → 529 too).
  So `%Y-%m-%d %H:%M` is safe; no non-portable `%-m` formatting is needed on Windows.
- Response is a flat JSON array of 26-key objects. No envelope, no paging.

### 3.2 `delivery_date` is unusable as a trip-end or GPS window boundary

The initial instruction was to fetch GPS from booking date to delivery date. **It is date-only.**

- 318/529 rows carry `delivery_date` at exactly `00:00:00`.
- On genuinely arrived trips it reads e.g. `28-Aug-2026 00:00:00` while the real arrival
  `ata_time` is `28-Aug-2026 15:41:05`.

Using it as a window end truncates the GPS trail to midnight *before* the truck arrived.
**`ata_time` is used instead**, for both `dt_trip_ata` and `dt_trip_end`.

Measured `dt_booking → ata_time` windows on the 274 arrived trips:

| min | median | p90 | max | negative |
|---|---|---|---|---|
| 0.01 h | 11.62 h | 23.38 h | 44.32 h | 0 |

### 3.3 `ata_time` is the arrival flag, not just a timestamp

| | count |
|---|---|
| closed local trips in the day | 529 |
| with `ata_time` | 274 |
| without `ata_time` | 255 |

Close reasons split cleanly along that line:

```
WITH ata_time (274)          WITHOUT ata_time (255)
  DESTINATION REACHED BY       TRIP CLOSED BY NEXT UPLOAD   130
    POLY GEO            183    MULTIPLE UPLOAD               61
  DESTINATION REACHED BY       TRIP CLOSE BY GRN             47
    GEO                  91    NEW TRIP FOUND AT
                                 TRANSPORT PARK              17
```

So `ata_time IS NOT NULL ≡ close_reason LIKE 'DESTINATION REACHED%'` — the same identity that
already holds on zonal data, where `DESTINATION REACHED` (4,436 rows) is the only reason with
an arrival time and all 779 `NEW TRIP FOUND`, 199 `TRIP CLOSE BY GRN` etc. have `ata` NULL.

Local's arrival rate is **274/529 = 51.8%**, against zonal's 75.8%. This matters when the two
scopes are compared on a chart — the valid-trip denominators differ materially.

### 3.4 Existing duration parser cannot read the local format, and fails silently

```
' 4 Hours 24 Minutes 34 Seconds'  -> None
' 15 Hours 59 Minutes 22 Seconds' -> None
'1 Days 05:36'                    -> 1776   (zonal colon format, works)
```

`_DUR_RE` (`tta_ingestion.py:147`) only matches `(N Days)? HH:MM(:SS)?`. The local feed sends
words. `transit_time` is non-blank on 483/529 rows and `plant_vivo` on 318/529 — all of which
would land as NULL.

Worse, `parse_duration_min` returns `None` indistinguishably from "upstream sent NA", where
`parse_dt` at least logs `"Unparseable datetime"`. Token vocabulary observed, singular **and**
plural, with components omitted when zero:

```
Days/Day, Hours/Hour, Minutes/Minute, Seconds/Second
e.g. ' 1 Hour 54 Minutes 51 Seconds', '  10 Minutes 42 Seconds'
```

### 3.5 Partner and lane identity unify — after splitting embedded codes

All four code-bearing fields parse **529/529** with `^(.*?)\s*\(\s*([^)]+?)\s*\)\s*$`:

| field | name | code |
|---|---|---|
| `transporter` | `SIDHU TRAILOR SERVICE` | `0000015806` |
| `consignee` | `CRM Complex Bara` | `0000604628` |
| `destination` | `CRM BARA` | `C036` |
| `load_plant` | `Hot Strip Mill` | `067` |

- Zonal `i_trans_id` uses the identical 10-digit zero-padded format, and **33 of 36** local
  transporter codes already exist in zonal data (zonal has 78 distinct transporters).
- **All 20** local destination names match zonal `s_dest_node_name` once the code suffix is
  stripped.

This is why normalisation belongs at the ingest boundary. Storing `"CRM BARA ( C036 )"` raw
would create a phantom lane sitting next to the real `"CRM BARA"`, splitting one lane into two
with no error surfaced anywhere.

### 3.6 Trip-number namespaces do not collide

- Zonal: `28,827,950 → 29,217,749`
- Local: `767,500 → 768,094` in a single day (~600/day)

At ~600/day the local sequence needs roughly 126 years to reach zonal's floor. Collision is a
non-issue, but `tta_trips.i_trip_no` is a bare PK with nothing enforcing it, so a cheap ingest
guard is included rather than relying on the observation holding forever.

### 3.7 `geo_id` is an upstream identifier, not a local foreign key

Local sends `geo_id` in 669–1224 (8 distinct non-zero values; 228/529 are `0`).
`geofences.i_fence_id` is a local `AUTO_INCREMENT` with 65 rows — **0 of 8 match**.

It is eTrans's own destination-fence id. Stored for future reconciliation, named to make the
absence of a join obvious.

### 3.8 Volume

**529 closed local trips per day**, versus 5,882 zonal trips in total across months. GPS is
fetched one request per trip, so local is roughly two orders of magnitude more ingestion work
than zonal. See §9.

### 3.9 Other field facts

- `device_id` present on 529/529. `driver_name` real on 315/529 (rest `N/A`).
- `consigner_name` values (`TATA STEEL-JSR` 394, `TATA STEEL- TSPDL` 36, `TATA STEEL-CRM BARA` 26,
  `TSPDL_TUBES` 11, …) match the zonal `s_cnr_name` pattern. All zonal rows are `i_cnr_id = 540`;
  local carries no `cnr_id`, so it is injected.
- `clean()` already nulls `NA`, `N/A` and `"   "`. `parse_dt` already handles `28-Aug-2026 18:37:00`.
  Neither needs changing.
- `dt_trip_start` is never before `dt_booking` (0/529).

---

## 4. Design decisions

| Decision | Choice | Why |
|---|---|---|
| Storage | Same `tta_trips` table + a scope column | Two load-bearing edits light up all 9 analytics pages, every TTA drill-down and all 4 transporter endpoints. GPS, geofence, retention and waypoint machinery keep working untouched because they key on `i_trip_no`. A separate table would need a parallel GPS stack and a UNION in every KPI. |
| Scope column | New `s_trip_scope`, **not** `c_trip_type` | `c_trip_type` is upstream passthrough (`tta_ingestion.py:300`). Writing an app-derived value into a provider-owned column makes it upstream-owned for some rows and app-owned for others. |
| Identity | Keep `i_trip_no` as PK, add an ingest guard | Changing to a composite PK means altering the FK and unique index on `tta_trip_gps`, which has held 22M+ pings. Prohibitive for a risk measured at ~126 years away. |
| Mapping | Rename-and-delegate adapter | Normalise local keys onto the canonical names `map_trip_row` already understands, then reuse it. Avoids a second full mapper drifting out of sync with the first. |
| Trip end | `ata_time` | §3.2. `delivery_date` is date-only. Local has no `trip_closing_dt` equivalent. |
| GPS window end for the 255 non-arrived | `dt_trip_start + transit_time` | Recovers a trail for 209 of 255 from a measured duration. **Not** `eta_time` — that is a *planned* time, and `TRIP CLOSED BY NEXT UPLOAD` (130 rows) means another trip started on that vehicle, so extending to a plan would pull the next trip's pings into this trip's trail. |
| Phase one status | Closed only | Preserves the undocumented invariant that every row in `tta_trips` is finished. See §11. |

---

## 5. Schema

New migration `migrations/add_trip_scope.sql`, appended to the ordered list in
`bootstrap.py:101-124`. House pattern: fresh installs get the columns from the base
`schema_tta.sql`, this `ALTER` adds them to existing DBs, and the bootstrapper's errno
tolerance (1060 duplicate column, 1061 duplicate key) makes re-running a no-op.

### 5.1 `tta_trips`

```sql
ALTER TABLE tta_trips
    ADD COLUMN s_trip_scope      VARCHAR(10)  NOT NULL DEFAULT 'ZONAL' AFTER s_trip_type_desc,
    ADD COLUMN s_load_plant      VARCHAR(255) NULL AFTER s_org_node_name,
    ADD COLUMN s_load_plant_code VARCHAR(20)  NULL AFTER s_load_plant,
    ADD COLUMN s_dest_node_code  VARCHAR(20)  NULL AFTER s_dest_node_name,
    ADD COLUMN s_cne_code        VARCHAR(50)  NULL AFTER s_cne_name,
    ADD COLUMN i_ext_geo_id      INT          NULL AFTER s_final_dest;

CREATE INDEX idx_tta_trips_scope ON tta_trips (s_trip_scope, dt_trip_start);
```

`DEFAULT 'ZONAL'` backfills the existing 5,882 rows in place — that is the "mark trips as
zonal" half of the requirement, done by the migration itself.

`i_ext_geo_id` is named for what it is: eTrans's geofence id. It does **not** reference
`geofences.i_fence_id` (§3.7), and no FK is declared.

### 5.2 `tta_trip_metrics`

Only one genuinely new column. The rest of the local payload already has a home here:
`s_transit_time`/`i_transit_time_min`, `s_plant_vivo`/`i_plant_vivo_min`, `i_cne_pin`,
`s_material_desc`, `dt_delivery`, and `raw_json`.

```sql
ALTER TABLE tta_trip_metrics
    ADD COLUMN s_ship_to_address VARCHAR(500) NULL AFTER i_cne_pin;
```

### 5.3 Field mapping, local feed → columns

| Local key | Destination | Note |
|---|---|---|
| `trip_no` | `tta_trips.i_trip_no` | |
| `vehicle_no` | `s_asset_id` | |
| `vehicle_type` | `s_asset_type` | renamed from `asset_type` |
| `consigner_name` | `s_cnr_name` | renamed from `consignor` |
| — | `i_cnr_id` | injected as `540` |
| `origin` | `s_org_node_name` | |
| `load_plant` | `s_load_plant` + `s_load_plant_code` | code split |
| `destination` | `s_dest_node_name` + `s_dest_node_code` | code split; name must match zonal |
| `consignee` | `s_cne_name` + `s_cne_code` | code split |
| `transporter` | `s_trans_name` + `i_trans_id` | code split; joins to zonal transporters |
| `dt_booking` | `dt_booking` | |
| `dt_trip_start` | `dt_trip_start` | |
| `eta_time` | `dt_trip_eta` | renamed from `eta` |
| `ata_time` | `dt_trip_ata` **and** `dt_trip_end` | §3.2 |
| `close_reason` | `s_close_reason` | renamed from `trip_closed_reason` |
| `device_id` | `s_device_id` | |
| `driver_name` | `s_driver_name` | |
| `driver_mobile_no` | `s_driver_mobile_no` | renamed from `driver_no` |
| `card_no` | `s_card_id` | |
| `invoice_no` | `s_invoice` | |
| `geo_id` | `i_ext_geo_id` | `0` normalised to NULL |
| — | `s_trip_scope` | injected as `'LOCAL'` |
| — | `c_trip_status` | injected from the request's `tripStatus` |
| `transit_time` | `metrics.s_transit_time` + `i_transit_time_min` | needs §7 parser |
| `plant_vivo` | `metrics.s_plant_vivo` + `i_plant_vivo_min` | needs §7 parser |
| `delivery_date` | `metrics.dt_delivery` | stored, never used as a boundary |
| `material_desc` | `metrics.s_material_desc` | |
| `consignee_pin` | `metrics.i_cne_pin` | |
| `ship_to_address` | `metrics.s_ship_to_address` | |
| *(whole record)* | `metrics.raw_json` | lossless, as for zonal |

---

## 6. Config

New settings in `config/settings.py`, documented in `.env.deploy.example`:

| Setting | Default |
|---|---|
| `TMS_LOCAL_TRIP_ENDPOINT` | `/vehicle/track/tripDetailsTtaLocalReport` |
| `TMS_LOCAL_TRIP_DATE_FORMAT` | `%Y-%m-%d %H:%M` |
| `TMS_LOCAL_SYNC_ENABLED` | `0` (off until first supervised run) |
| `TMS_LOCAL_SYNC_INTERVAL_MINUTES` | `60` |
| `TMS_LOCAL_SYNC_LOOKBACK_MINUTES` | `180` |
| `TMS_LOCAL_CNR_ID` | `540` |

Auth reuses `TmsAuthClient` unchanged — same host, same bearer token, same 401
invalidate-and-retry.

---

## 7. Duration parser

Extend `tta_ingestion.py` to accept the word form alongside the existing colon form:

- Optional, order-independent `N Day(s) / Hour(s) / Minute(s) / Second(s)` components,
  any of which may be absent.
- Seconds are parsed then **truncated** for the `_min` columns (the column contract is minutes).
  This matches the existing colon parser, which captures an optional seconds group and never
  uses it. The raw string is preserved in `s_*` as it already is for zonal.
- A value that is non-empty after `clean()` but still unparseable logs a warning, matching
  `parse_dt`'s behaviour. This is what makes a future format drift on **either** feed visible
  as log noise instead of quietly empty KPIs.

The existing colon-format behaviour must be preserved exactly — `'1 Days 05:36' -> 1776`,
`'14:29' -> 869` are regression cases.

---

## 8. Fetch and ingest

- `fetch_local_trips(from_dt, to_dt, status)` in `tta_api_sync.py`, alongside `fetch_trips`.
  POSTs the endpoint, returns a flat list, logs through `etl_log` with `kind="trips_local"`.
- `normalize_local_trip(raw, status)` — the rename-and-delegate adapter of §5.3. Returns a
  dict in the canonical feed vocabulary; `map_trip_row` and `map_metrics_row` then run unchanged.
- **Ingest guard:** before upserting, if a local `trip_no` matches an existing row whose
  `s_trip_scope` is `ZONAL` (or vice versa), **skip that trip**, log at ERROR, and record it in
  the run row's error field — do not overwrite, and do not abort the run. One anomalous row
  must not stop a 529-trip window, but it must not pass unnoticed either. Cheap insurance
  against the namespaces ever converging (§3.6).
- Everything downstream — `_upsert`, `_sync_legacy_trip`, `derive_fence_metrics`,
  `i_gps_ping_count` maintenance — runs as-is.

### GPS window

```
start = dt_booking
end   = ata_time
        or dt_trip_start + transit_time     (recovers 209 of the 255 non-arrived)
        or  → no window; ingest the trip row with an empty trail
```

The final branch is existing behaviour, not new: `_build_block_safe` (`tta_api_sync.py:159-161`)
already returns a trip with empty GPS when no window resolves, explicitly "not a failure".

Same waypoint endpoint, same `_fetch_gps_resilient` retry/backoff, same `uq_gps_ping`
`INSERT IGNORE` dedup.

---

## 9. Scheduling and volume

At 529 trips/day with p90 23-hour GPS windows, local is roughly two orders of magnitude more
ingestion work than zonal. Two consequences that are not optional:

1. **Use `iter_block_batches`, not `fetch_blocks`.** `run_sync` currently calls the unbounded
   `fetch_blocks` at `tta_api_sync.py:435` despite the docstring at `:256-260` warning that this
   is the shape that OOM'd the box on 2026-08-26 with 22,723,069 pings. The local job must use
   the memory-bounded path from the first run.
2. **Separate watermark and separate run rows.** Watermark key `tta_api_sync_local`, so a local
   failure never holds the zonal window and vice versa. `tta_sync_runs` gains a
   `s_trip_scope VARCHAR(10) NOT NULL DEFAULT 'ZONAL'` column so the ETL screen can tell the two
   apart. Note this table is **not** in `migrations/` — it is created by inline DDL in
   `tta_api_sync.py:306-337`, which already carries a tolerated `ALTER … ADD gps_failed`. The
   new column follows that same pattern rather than getting a migration file, keeping the
   table's definition in one place. (Its absence from `migrations/` and from the
   `docs/DATABASE_SCHEMA.md` catalog is pre-existing and out of scope here.)

The existing non-blocking `_sync_lock` is shared, so local and zonal syncs serialise rather
than competing for GPS workers.

Backfill is deliberately chunked and does not move the watermark, matching zonal behaviour.

---

## 10. Filter plumbing

Two load-bearing edits:

| # | File | Change |
|---|---|---|
| 1 | `api/tta_dashboard.py:21-63` | `trip_scopes` query param in `dashboard_filters` |
| 2 | `services/tta_dashboard.py:232-243` | One tuple in the declarative `(param, column)` list in `apply_filters` |

Those two light up all 13 `/tta/dashboard/*` endpoints, every TTA-source drill-down and all
4 `/transporters/*` endpoints, because they share the dependency and the cached frame.

Seven supporting edits:

| File | Change |
|---|---|
| `services/tta_dashboard.py:49-85` | `t.s_trip_scope` in `_LOAD_SQL` |
| `services/tta_dashboard.py:126-215` | Surface it as `trip_scope` in `load_df` |
| `services/tta_dashboard.py:30-31` | Add to `GROUP_FIELDS` so it can be grouped/pivoted |
| `services/tta_dashboard.py:586-595` | Populate the dropdown option list in `meta()` |
| `services/tta_dashboard.py:598-604` | Add to `RECORD_COLS` for the Data Explorer |
| `services/drilldown_catalog.py:85-89` | Add to `TTA_FILTERS` |
| `frontend/src/services/ttaDashboard.ts:4-32` + `components/tta/dashboard/FilterBar.tsx` | `tripScopes` in `TTAFilters`, `filtersToParams`, and a `MultiSelect` |

`FilterContext.tsx` is fully generic and needs no change.

Docs to update: `docs/CHARTS.md:9` (filter vocabulary), `docs/DATABASE_SCHEMA.md` (new columns),
`docs/CONSIGNOR_SCOPED_API_FILTERS.md:29-49`.

---

## 11. The open-trip invariant

All 5,882 current `tta_trips` rows are `c_trip_status = 'Close'`. Nothing in `apply_filters`
filters on trip status because nothing ever had to. This is an undocumented invariant the whole
analytics stack rests on.

Phase one keeps it by ingesting `'C'` only.

**Before phase two ingests open trips**, the completed-trip population rule must be made
explicit in `load_df` — otherwise `otd_pct`, `avg_transit` and `avg_delay_when_late` silently
begin averaging unfinished journeys across all 9 analytics pages. This is recorded here so
phase two does not start without it.

---

## 12. Testing

Unit:

- Duration parser: word forms (singular, plural, omitted components), the two zonal colon-format
  regression cases, blank/`NA`, and the unparseable-logs-a-warning path.
- Code splitter: all four fields, plus names with no parenthesised code, and names containing
  their own parentheses.
- `normalize_local_trip`: the two payload samples in this document map to the expected canonical
  dict, including `geo_id: 0` → NULL and the injected `i_cnr_id` / `s_trip_scope` / `c_trip_status`.
- GPS window resolution: arrived trip → `ata_time`; non-arrived with transit → derived end;
  non-arrived without transit → no window.

Integration (against a test DB):

- Migration is idempotent — applying twice is a no-op, and existing rows come out `ZONAL`.
- Ingest guard raises on a scope collision rather than overwriting.
- Re-ingesting the same window produces no duplicate trips and no duplicate pings.
- A local destination lands as `CRM BARA`, not `CRM BARA ( C036 )`, and groups onto the same
  lane as the zonal row.
- `apply_filters` with `trip_scopes=['LOCAL']` returns only local rows, and KPI counts reconcile
  with an unfiltered count minus zonal.

---

## 13. Risks

| Risk | Mitigation |
|---|---|
| GPS volume at 529 trips/day OOMs the box as it did on 2026-08-26 | Memory-bounded `iter_block_batches` from the first run; local sync ships disabled and is enabled after a supervised backfill |
| `dt_trip_start + transit_time` is unreliable on administratively-closed trips | Only used for the 209 non-arrived trips that carry a transit figure; those trips are excluded from KPIs by the existing `dt_trip_ata IS NOT NULL` convention regardless, so the blast radius is GPS density only |
| Local and zonal arrival rates differ materially (51.8% vs 75.8%) | Documented in `docs/CHARTS.md`; comparison charts must show the valid-trip denominator per scope |
| GPS retention fence guard blocks local pings from purge | Local trips flow through `derive_fence_metrics` like zonal, so they get `tta_trip_fence_metrics` rows; verify after the first backfill that `trips_blocked_from_purge` does not climb |
| A future eTrans format change silently empties a duration column | §7 makes unparseable-but-non-empty log a warning |
| `s_trip_scope` needs backfilling if the migration's DEFAULT is later dropped | Column is `NOT NULL DEFAULT 'ZONAL'`; no separate backfill step exists to forget |

---

## 14. Open questions

None blocking. Two deferred:

1. Whether eTrans exposes a closed-trip endpoint for *zonal* trips with the same
   `tripStatus O/C` shape, which would let both feeds share one fetch path.
2. Whether `i_ext_geo_id` can be reconciled against authored `geofences` rows, which would give
   local trips destination-fence linkage without GPS-based derivation.
