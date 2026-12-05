# Learning notebook — the eTrans ETL (how data gets in, today)

Follow-on to [tta-gps-pipeline.md](tta-gps-pipeline.md), which covered the ingest funnel
(`ingest_blocks`, idempotent writes, the four storage layers) as of 2026-08-27. Since then the
ETL grew a second feed, a late-close recheck, per-delivery legs, per-trip GPS facts, a 30-day
ping purge and a one-off initial load. This notebook is about that machinery: what runs, when,
and why each piece exists.

Appended to, never overwritten — one section per pass.

---

## Pass 1 — Orient (2026-10-20)

### The situation

eTrans is the system of record. The customer opens the eTrans app next to ours and checks our
numbers against it: trip counts per day, delivery times, detention. If one closed trip is
missing, or a release time is stale, it shows up as a mismatch on their screen.

So the ETL has one job: keep a complete, exact copy of eTrans's closed trips and their GPS
trails, and turn the GPS into per-trip numbers before the raw pings get deleted. Nothing else in
the app works without it — every dashboard reads what this code wrote.

### Five facts about the source, and what each one forced

Almost every part of the ETL exists because of one fact about how eTrans behaves. Learn the facts
and the code mostly explains itself.

| # | What eTrans does | What it forced in our code | Where |
|---|---|---|---|
| 1 | Returns **closed trips only**, filed under their **departure** date. A trip that leaves Monday and closes Thursday is invisible until Thursday, and then it appears under Monday. | Each run re-asks old departure dates: 10 days back for zonal, 96 hours for local. Only legs we don't have yet get loaded. | `recheck_late_closures` `tta_api_sync.py:640` |
| 2 | Sends **one record per delivery**. A 3-drop trip is three rows with the same `trip_no` and `trip_seq` 1..3. | The key is `(trip_no, trip_seq)`, stored in `tta_trip_legs`. Trips are counted as distinct `trip_no`, deliveries as rows. | `leg_key` `:536` |
| 3 | Keeps **editing closed records** — gate-out time, detention, close reason arrive after closing. | The recheck also compares 9 "mutable" columns on stored legs and reloads any that changed. | `MUTABLE_LEG_COLS` `:567`, `changed_legs` `:572` |
| 4 | Serves GPS as **a separate request per trip**, often thousands of pings each. | Trips are processed in batches of 25 with 8 parallel GPS workers, and each batch is written and dropped before the next. Peak memory no longer depends on how wide the window is. | `iter_block_batches` `:316` |
| 5 | GPS is **too big to keep forever** (35M pings by October). | Each trip's GPS is boiled down to per-trip fact tables *at load time*. Raw pings are archived and deleted after 30 days, and the purge refuses to delete a trip's pings until its facts exist. | `ingest_and_derive` `:458`, `FENCE_GUARD_SQL` `db_maintenance.py:72` |

### The nouns

```mermaid
mindmap
  root((ETL))
    Source
      Feed
        ZONAL hourly
        LOCAL every 15 min
      Record = one delivery
    Bookkeeping
      Window
        from watermark minus overlap
        capped at 24 h
      Watermark
        last covered end time
      Lock
        one sync at a time, all processes
    Work
      Batch of 25 trips
      Block = trip plus its GPS
      Leg = trip_no plus trip_seq
    After load
      Facts per trip
      Rollups every 6 h
      Purge after 30 days
```

**Window** — the departure time range one run asks for. **Watermark** — the end of the last window
that was fully loaded, saved in `app_settings`; the next window starts there, minus an overlap.
**Block** — one trip plus its GPS trail, the shape `ingest_blocks` accepts.
**Facts** — per-trip summaries of the GPS (`gps_trip_summary`, `_day`, `_grid`, `_waypoint_hour`,
`_alerts`) that every GPS KPI reads instead of raw pings.

### A day of the scheduler

All jobs run inside the backend process on one APScheduler (`core/scheduler.py`). Production values
from `.env.deploy.example`:

| When | Job | Function |
|---|---|---|
| every 60 min | Zonal sync: new window + 10-day recheck | `run_sync` `tta_api_sync.py:847` |
| every 15 min | Local sync: new window + 96 h recheck | `run_local_sync` `tta_local_sync.py:247` |
| every 6 h | Rebuild rollups (network, waypoints, hotspots) from the facts | `run_waypoint_refresh` `:1048` |
| 02:30 IST | Archive + delete pings older than 30 days (guarded) | `_purge_job` `scheduler.py:130` |
| 03:00 IST | mysqldump (raw pings excluded) + binlog trim | `_backup_job` `scheduler.py:157` |
| once, at go-live | Load 44 days of history, one day at a time, resumable | `initial_load.load` `initial_load.py:75` |

Zonal and local have separate watermarks so one feed's failure never holds the other
(`scheduler.py:186-197`), but they share one lock, so they never load at the same time.

### One run, end to end

```mermaid
flowchart TD
  T[Scheduler tick] --> L{Take sync lock<br/>thread lock + MySQL GET_LOCK}
  L -- busy --> SKIP[skip this tick]
  L -- got it --> W[Window = watermark - overlap .. now<br/>capped at 24 h]
  W --> TR[Ask eTrans for closed trips<br/>that departed in the window]
  TR --> B[Split into batches of 25]
  B --> G[Fetch GPS per trip<br/>8 workers, 3 retries]
  G --> I[ingest_blocks<br/>upsert trips + legs, insert pings]
  I --> D[Derive while pings are here<br/>fences, stops, route, GPS facts]
  D --> B
  D --> R[Late-close recheck<br/>re-ask old departure dates,<br/>load only new or changed legs]
  R --> H{Any GPS fetch failed?}
  H -- yes, under 3 tries --> HOLD[keep watermark,<br/>retry window next run]
  H -- no, or gave up --> ADV[move watermark to window end]
  HOLD --> LOG[record run in tta_sync_runs]
  ADV --> LOG
```

### What to take away from this pass

**1. The source's semantics design your pipeline.** The hardest bug this ETL had was not in our
code: eTrans filters by departure but only returns closed trips. A normal incremental load
("give me what's new since last time") silently loses every trip that closes after its window was
synced — 81% of zonal trips close on a later date than they depart. The question to ask of any
source API: *what exactly does the date filter mean, and can a record appear in a window after
I've already read it?*

**2. Incremental load = watermark + overlap + idempotent writes.** You remember where you got to,
start a little before it, and make writing the same row twice harmless. Each part covers a hole in
the other two. The recheck is the same idea pushed further: a much larger overlap, made cheap by
only fetching GPS for legs we don't already have.

**3. Derive before you delete.** If raw data has a retention limit, every number built from it has
one chance to be computed. Here that rule is enforced in two places: derivation runs inside the
load, and the purge refuses to delete a trip's pings until its derived rows exist.

### Confidence register

| Claim | Confidence | Evidence |
|---|---|---|
| eTrans filters by departure and returns closed trips only | Observed (measured against the live API, 2026-10-18) | `recheck_late_closures` docstring `:642-658`; memory note etrans-feed-semantics |
| 81% of zonal records close on a later date than departure | Observed once, one sample | measured 2026-10-18 |
| Both feeds can't load at once, even from two backends | Observed | `_SyncLock` `tta_api_sync.py:53-108` |
| Purge never deletes pings whose facts are missing | Observed | `FENCE_GUARD_SQL` `db_maintenance.py:72-79`, used at `:212` |
| The 24 h window cap exists to make re-enabling an idle feed safe | Observed (docstring) | `cap_window` `:413-444` |

### What was read for this pass

`core/scheduler.py` (full), `tta_api_sync.py` L1–703 and L847–1046, `tta_local_sync.py` L1–152,
`initial_load.py` (most), `gps_trip_facts.py` header, `db_maintenance.py` purge guard,
`.env.deploy.example` schedule values.

**Not yet opened in this pass:** `tta_ingestion.ingest_blocks` internals (covered in August),
`tms_auth.py`, `tta_local_adapter.py`, `geofence.derive_fence_metrics`, `tta_hotspots`,
`trip_route`, the ETL API routes and the ETL screen.

### Check yourself

1. A zonal trip departs 14 Oct 09:00 and closes 17 Oct 18:00. Which run loads it, and through which
   function?
2. eTrans's GPS endpoint is down for 5 hours. What happens to the zonal watermark on runs 1, 2 and 3?
3. Why would deleting `gps_trip_summary` rows for old trips be far worse than deleting old pings?

<details><summary>Answers</summary>

1. The first zonal run after 17 Oct 18:00. Its normal window covers only the last couple of hours of
   departures, so it misses the trip; the recheck re-asks 14 Oct, sees a leg it doesn't have, and
   loads it (`recheck_late_closures`).
2. Runs 1 and 2 hold it, so they retry the same window (`should_hold`). On run 3
   (`TMS_SYNC_MAX_HOLD_RUNS=3`) it gives up, advances the watermark and reports the trips as
   permanently deferred. Later, the recheck notices those trips have 0 pings and re-fetches their GPS
   (`gps_missing`) — that self-heals within the 10-day recheck range.
3. Pings older than 30 days are already gone, so their facts can't be rebuilt. The facts are the only
   copy of the GPS history.

</details>

### Open questions

1. The local feed has ~14% trips with no resolvable GPS window. Is that a data gap in eTrans or in how
   we compute the window (`local_gps_window`)?
2. A trip that closes more than 10 days after departure is never picked up by the recheck. How often
   does that happen? (Longest seen in October: 8 days.)

---

## Pass 3 — Trace: one record from eTrans to the tables (2026-10-20)

Asked for directly: "what happens with the data fetched from upstream, how is it transformed, and
which tables are populated". Pass 2 (shape) was skipped on request.

### The short answer

Every eTrans record goes through four steps: **fetch → normalise → write → derive**. The write step
fills the core tables straight from the record. The derive step reads the pings just written and
computes per-trip numbers. A 6-hourly job then rolls those per-trip numbers up into network-wide
tables. Last, pings older than 30 days are archived and deleted.

```mermaid
flowchart LR
  API[eTrans trip record<br/>+ GPS pings] --> N[Normalise<br/>local adapter, clean, parse]
  N --> CORE[(Core<br/>consignors, tta_trips,<br/>tta_trip_metrics, tta_trip_legs,<br/>tta_trip_gps)]
  N --> LEG[(Legacy mirror, ZONAL only<br/>drivers, vehicles, locations,<br/>customers, trips, summaries)]
  CORE --> DER[(Per trip, same batch<br/>fence metrics, stops, route,<br/>gps_trip facts)]
  DER --> ROLL[(Every 6 h<br/>waypoints, network aggs,<br/>place grid, hotspot clusters)]
  CORE -. after 30 days .-> ARCH[archive .jsonl.gz<br/>then delete pings]
```

### Step 0 — two kinds of request

| Request | What comes back | Code |
|---|---|---|
| Zonal: `POST /vehicle/track/ttaReport/{entity}` with a departure date range and `tripStatus=Close` | one JSON record per **delivery** | `fetch_trips` `tta_api_sync.py:184` |
| Local: `tripDetailsTtaLocalReport` with a departure **timestamp** range | same idea, different field names | `fetch_local_trips` `tta_local_sync.py:91` |
| Per trip: `GET /vehicle/trip-analysis/waypoints?vehicle=&fromDt=&toDt=` | the GPS pings for that truck over the trip's window | `fetch_gps` `tta_api_sync.py:202` |

Zonal asks for GPS from booking (or departure) to gate-out (or arrival, or closing). Local uses
booking to arrival, or departure + declared transit time when arrival is missing
(`local_gps_window`). A block = `{vehicle, trip, gps}` is what moves on.

### Step 1 — normalise (local feed only)

`normalize_local_trip` (`tta_local_adapter.py`) makes a local record look like a zonal one, so one
mapper handles both:
- renames 7 keys (`consigner_name`→`consignor`, `eta_time`→`eta`, `close_reason`→`trip_closed_reason`, …);
- splits the code out of 4 names: `CRM BARA ( C036 )` → name `CRM BARA`, code `C036`. Without
  this, the same destination would be two different lanes, one per feed;
- `ata_time` becomes both arrival and close time (`delivery_date` is date-only, midnight);
- status `C` → `Close`, and the untouched original is kept for `raw_json`.

### Step 2 — clean and type every field

The mappers (`map_trip_row` `tta_ingestion.py:350`, `map_metrics_row` `:406`, `map_gps_row` `:454`)
read each field through small parsers:

| Parser | Turns this | Into this |
|---|---|---|
| `clean` `:104` | `NA`, `N/A`, blanks | `NULL` (never 0) |
| `parse_dt` `:117` | `17-10-2026 16:26:15` and other formats | `DATETIME` |
| `parse_duration_min` `:206` | `1 Days 05:36`, `4 Hours 24 Minutes 34 Seconds` | `1776`, `264` minutes |
| `parse_delivery_delta_min` `:230` | `Before By 1 Days 18:24`, `Delayed By 02:10` | `-2544`, `+130` (early is negative) |
| `parse_status` `:247` | `Moving 51 km/h`, `Stopped` | `is_moving=1, speed=51` / `is_moving=0` |
| `split_code` `:166` | `SIDHU TRAILOR SERVICE ( 0000015806 )` | name + transporter code |

The text originals are kept next to the minutes (`s_transit_time` and `i_transit_time_min`), and the
full record is saved as `raw_json` on `tta_trip_metrics`. A ping with no lat, long or timestamp is
dropped. `geo_id = 0` becomes `NULL` (eTrans uses 0 for "no fence").

### Step 3 — write, in this order, one record at a time (`ingest_blocks` `:744`)

| # | Table | How | Key | Notes |
|---|---|---|---|---|
| guard | — | skip record | — | if the trip number is already stored under the **other** feed (`:780`) |
| 1 | `consignors` | upsert | `i_cnr_id` | the tenant |
| 2 | `tta_trips` | upsert | `i_trip_no` | one row per trip; ~40 header columns |
| 3 | `tta_trip_metrics` | upsert | `i_trip_no` | durations, distance, delivery status, `raw_json` |
| 3b | `tta_trip_legs` | upsert | `(i_trip_no, i_trip_seq)` | **one row per delivery**; the KPIs read this |
| 4 | `drivers`, `vehicles`, `locations`, `customers` | look up, insert if new | name / asset / mobile | **ZONAL only** |
| 4 | `trips` (legacy) | upsert | `dispatch_entry_no` | one row per delivery: `30284265`, `30284265-2`, …; computes duration, avg speed, ETA met |
| 4b | `tta_trips` | update | — | multi-drop header: earliest booking, latest close and its reason (`apply_trip_header_rule` `:720`) |
| 5 | `tta_trip_gps` | `INSERT IGNORE` in batches | `(i_trip_no, s_device_id, dt_message)` | re-fetching a ping does nothing |
| 5b | `tta_trips.i_gps_ping_count` | update | — | real `COUNT(*)`, not `+=` |
| — | commit | | | after every record |
| 7 | `driver_summary`, `vehicle_summary`, `route_summary`, `daily_fleet_stats`, `route_time_patterns` | delete + rebuild **only the touched** drivers/vehicles/routes/dates | | after the batch (`refresh_summaries_incremental`) |

**A 3-drop zonal trip ends up as:** 1 row in `tta_trips`, 1 in `tta_trip_metrics`, 3 in
`tta_trip_legs`, 3 in `trips`, and its pings in `tta_trip_gps`. `tta_trip_metrics` holds whichever
drop arrived **last** (steps 2–3 overwrite on each record), which is why per-delivery KPIs read
`tta_trip_legs` and never fill a blank delivery field from the trip row.

LOCAL trips skip step 4: the legacy tables have no feed column, so 529 local hops a day would blend
into every old dashboard with no way to filter them out (`:815-821`).

### Step 4 — derive per trip, in the same batch (`ingest_and_derive` `tta_api_sync.py:458`)

Runs right after each batch of 25 is written, while the pings are certainly there.

| What | Tables | Code |
|---|---|---|
| Geofence entry/exit times and dwell at plant and customer | `tta_trip_fence_metrics`, `tta_trip_fence_visits` | `geofence.derive_fence_metrics` |
| Stops and GPS silences | `gps_stop_events`, `gps_silence_events`, `gps_stop_extract_log` | `tta_hotspots.extract_trips` |
| The trip's route line for the map | `tta_trip_route` | `trip_route.build_trip_routes` |
| Per-trip GPS facts behind every GPS KPI | `gps_trip_summary`, `gps_trip_day`, `gps_trip_grid`, `gps_trip_waypoint_hour`, `gps_trip_alerts` | `gps_trip_facts.derive_trip_facts` |

Each step catches its own errors, so a failure here never loses the trip or its pings. And the purge
won't delete a trip's pings until all four exist (`FENCE_GUARD_SQL`), so a failed step means pings
pile up instead of vanishing.

### Step 5 — every 6 hours, roll up (`run_waypoint_refresh` `:1048`)

First it catches up any trip that is missing facts, stops or a route. Then it rebuilds the
network-wide tables from the per-trip facts:

| What | Tables |
|---|---|
| Named places and how trucks use them | `tta_waypoints`, `tta_waypoint_stats` |
| Network rollups (states, grid, waypoints by hour) | `gps_waypoint_agg`, `gps_network_kpi`, `gps_grid_agg`, `gps_waypoint_hour_agg`, `gps_state_agg` |
| Suspicious-stop place grid | `gps_place_grid` |
| Hotspot clusters and facility anchors | `gps_stop_clusters`, `gps_stop_cluster_members`, `gps_facility_anchors`, `gps_hotspot_labels` |

### Step 6 — bookkeeping

| Where | What |
|---|---|
| `app_settings` | watermarks (`tta_api_sync`, `tta_api_sync_local`), hold counters (`…_hold`), initial-load progress (`initial_load_zonal/local`), last purge/backup results |
| `tta_sync_runs` | one row per run: window, counts, status, error |
| `logs/etl_events_<date>.jsonl` | the event log the ETL screen shows |

### Step 7 — after 30 days

`tta_trip_gps` rows of trips that ended more than 30 days ago are written to
`backups/archive/*.jsonl.gz`, then deleted (02:30 IST). Everything else stays.

### What to take away

1. **Normalise at the edge, map once.** The local feed differs in 7 names and 4 coded fields. Instead
   of a second mapper, an adapter makes local look like zonal, and one mapper does the rest. Two
   mappers drift apart; one can't.
2. **Keep the raw next to the typed.** `raw_json`, `s_transit_time` beside `i_transit_time_min`. When a
   parser turns out wrong, you can re-derive without asking the source again.
3. **Pick the write rule from the data's nature.** Records that change (trips, legs) are upserted;
   facts that never change (a GPS fix at an instant) are `INSERT IGNORE`d on a natural key.
4. **Grain is a per-table decision.** Trip grain (`tta_trips`), delivery grain (`tta_trip_legs`,
   `trips`), ping grain (`tta_trip_gps`), trip-fact grain (`gps_trip_*`), network grain (`gps_*_agg`).
   Most count bugs in this repo came from reading the wrong grain.

### Check yourself

1. eTrans sends drop 2 of a trip with detention `NA` while drop 1 has `01:26`. What is in
   `tta_trip_legs` for drop 2, and what is in `tta_trip_metrics`?
2. A local trip and a zonal trip both go to `CRM BARA ( C036 )`. How many lanes do the KPIs see?
3. The fence derivation throws for one batch. What happens to those trips' pings at the next 02:30 purge?

<details><summary>Answers</summary>

1. Drop 2's leg has `i_detention_min = NULL` (`clean` turns NA into NULL, never 0).
   `tta_trip_metrics` holds whichever drop arrived last. If that was drop 2, the trip row shows NULL
   too, which is why KPIs read the leg.
2. One. `split_code` turns the local `CRM BARA ( C036 )` into `CRM BARA`, the same as zonal sends.
3. Nothing. The purge guard needs a `tta_trip_fence_metrics` row, so the pings stay. A later
   catch-up derives it.

</details>

### Confidence register

| Claim | Status | Evidence |
|---|---|---|
| Write order and tables of `ingest_blocks` | Observed | `tta_ingestion.py:744-905` |
| `tta_trip_legs` key is `(i_trip_no, i_trip_seq)` | Observed | `migrations/schema_trip_legs.sql:33` |
| Legacy mirror is ZONAL only | Observed | `tta_ingestion.py:822` |
| Commit after every record | Observed | `:869`, inside the block loop |
| Tables written by each derive/rollup module | Observed (grep of INSERT/DELETE targets) | the modules listed in steps 4–5 |
| What each derived table *means* (fence dwell, stop rules) | Inferred from names and docstrings | modules not read in full |

### What was read for this pass

`tta_ingestion.py` L100–260 and L350–905 (full write path), `tta_local_adapter.py` header and maps,
`migrations/schema_trip_legs.sql` keys, `schema_tta.sql` keys, the INSERT/DELETE targets of
`geofence.py`, `tta_hotspots.py`, `trip_route.py`, `gps_trip_facts.py`, `tta_network.py`,
`tta_waypoints.py`, `tta_hotspot_clusters.py`, `route_suspicion.py`, `data_migration.py`, and
`run_waypoint_refresh`.

**Not opened:** the internals of the derive modules (how a stop or a fence visit is computed),
`refresh_summaries_incremental`'s SQL, `journey_metrics` / `eta_outcome` (covered in August).

---

## Pass 4 — Walkthrough with real numbers, and where to change things (2026-10-26)

Asked for: understand the whole ETL well enough to explain any number to a customer and to make
customer-requested changes yourself. Code re-read after the ETL Monitor commit (f020728), so line
numbers below are current and replace the ones in Pass 1 and Pass 3.

**Corrections to Pass 1.** Production (`.env.deploy.example`) uses batch 25, zonal recheck **12 days**
(`TMS_SYNC_RECHECK_DAYS=12`) and local recheck **168 h** (`TMS_LOCAL_RECHECK_HOURS=168`), not 10 days /
96 h. Your local `.env` uses batch 200 and a 60-minute local interval. Code defaults are in
`config/settings.py:174-278`.

### The run, as the code does it

**1. The tick.** APScheduler calls `_job` (`core/scheduler.py:99`), which reads the feed's config from
`app_settings` (`tta_sync_config`, editable on the ETL screen) and calls `run_sync`
(`services/tta_api_sync.py:937`). Local goes through `_local_job` (`scheduler.py:176`) to `run_local_sync`
(`services/tta_local_sync.py:267`). Both have the same shape; the differences are listed at the end.

**2. The lock.** `_sync_lock.acquire(blocking=False)` (`tta_api_sync.py:943`, class `_SyncLock` `:56`)
takes a Python lock and a MySQL `GET_LOCK`. If anything else is loading — the other feed, a backfill,
the purge, another backend on the same DB — this run returns `already_running` and does nothing.

**3. The window** (`run_sync` `:965-972`):

    window_end   = now
    window_start = watermark - lookback        (lookback = 120 min zonal, 180 min local)
    window_end   = min(window_end, watermark + 24 h)     <- cap_window :459

The watermark is a JSON value in `app_settings` (`get_watermark` `:750`). The lookback overlap means
each run re-asks the last two hours; duplicates are harmless because every write is an upsert or
`INSERT IGNORE`. The cap means a feed that was off for a week catches up 24 h per run instead of
asking for a week in one call.

**4. Ask eTrans for trips.** `iter_block_batches` (`:361`) → `_collect_trips` (`:304`) → `fetch_trips`
(`:221`): one POST per entity id with `fromDate/toDate` (dates only, `%Y/%m/%d`), `tripStatus=Close`.
Every call goes through `_request` (`:158`), which adds the token, retries once on 401, and writes a
line to the ETL event log. Trip-list calls retry on 429/5xx/timeouts after 5 s, 15 s, 45 s
(`_request_retrying` `:191`). Every record eTrans returns is handed to `RunRecon.seen` first, so the
reconciliation can later prove each one landed.

**5. Ask eTrans for GPS, per record.** Trips are cut into batches (`TMS_GPS_BATCH_SIZE`) and each batch's
GPS is fetched by 8 threads (`_build_batch` `:341`). For each record, `_build_block_safe` (`:275`) works
out the GPS window:

    from = booking_date, else dept_date
    to   = ata_out, else ata, else trip_closing_dt

and calls `_fetch_gps_resilient` (`:250`: 3 tries, 1.5 s / 3 s back-off). A record with no usable window
is not a failure, it just has no GPS. A record whose GPS failed all 3 tries is still stored, but its
trip number goes on the `failed` list.

**6. Store the batch.** `ingest_and_derive` (`:504`) → `ingest_blocks` (`tta_ingestion.py:767`). Per
record, inside one transaction:

| Step | Line | What |
|---|---|---|
| scope guard | `:816` | trip number already stored under the other feed → skip, list as missing |
| consignor | `:830` | upsert `consignors` |
| trip header | `:838` | upsert `tta_trips` from `map_trip_row` (`:350`) |
| metrics | `:842` | upsert `tta_trip_metrics` from `map_metrics_row` (`:406`), includes `raw_json` |
| leg | `:846` | upsert `tta_trip_legs` (`_upsert_leg` `:681`), key `(trip_no, trip_seq)` |
| legacy mirror | `:858` | ZONAL only: `drivers/vehicles/locations/customers/trips` (`_sync_legacy_trip` `:504`) |
| header rule | `:875` | multi-drop: booking/closing/reason picked from the legs (`apply_trip_header_rule` `:719`) |
| GPS | `:883` | `map_gps_row` (`:454`) then `INSERT IGNORE` into `tta_trip_gps` in chunks of 2000 |
| ping count | `:900` | `tta_trips.i_gps_ping_count = COUNT(*)` |
| commit | `:906` | per record; any error rolls back **that record only** and lists it in `failed_keys` |

A lost DB connection is the exception: it fails the whole run, so the window is retried
(`_is_connection_error` `:760`).

**7. Derive from the pings, same batch** (`ingest_and_derive` `:536-576`): fence metrics, stop events,
route line, per-trip GPS facts. Each step catches its own error. This must happen now, because pings
are deleted after 30 days.

**8. Late-close recheck** (`run_sync` `:1006-1018` → `recheck_late_closures` `:686`). eTrans files a trip
under its departure date but only returns it once it is closed. So each run re-asks every departure
day from 12 days back up to the window, one request per day. For each record it computes the leg key
(`leg_key` `:583`) and only rebuilds:

- legs not in `tta_trip_legs` yet (`stored_legs` `:595`) — trips that closed since;
- stored legs where any of 9 columns changed (`MUTABLE_LEG_COLS` `:613`, `changed_legs` `:618`) — eTrans
  fills in gate-out time and detention after closing;
- stored trips with 0 pings but a valid GPS window (`gps_missing` `:672`) — GPS that failed earlier.

Everything else costs nothing beyond the one trip-list request per day.

**9. Reconcile** (`:1029`). `RunRecon.finish` compares every record eTrans returned for the window against
`tta_trip_legs`. Whatever is not there goes into `etl_missing_records` with the reason. The counts land
on the run row: `i_upstream_records`, `i_stored_records`, `i_missing_records`.

**10. Move the watermark, or not** (`:1037-1055`, `should_hold` `:406`). If any GPS fetch failed, keep the
watermark so the same window is retried. After 3 runs on the same window (`TMS_SYNC_MAX_HOLD_RUNS`), give
up, move on, and say so in the run's errors. Then `_record_run` (`:833`) writes the `tta_sync_runs` row.
Status is `partial` if anything was deferred or missing, else `ok`.

### One real trip, with the numbers: 30328267

Zonal, TATA STEEL-TSPDL, truck OD04P4825, Jamshedpur → Kolkata area, 3 deliveries. Pulled from the local
DB on 2026-10-26 with a throwaway script (scratchpad `trace_trip.py`; takes a trip number as argument).

**What eTrans sent** (only delivery 2's text survives, see the gap below): `booking_date '22-10-2026
20:22:12'`, `dept_date '23-10-2026 15:18:06'`, `eta '25-10-2026 15:18:06'`, `ata 'NA'`, `ata_out 'NA'`,
`trip_closing_dt '24-Oct-2026 15:08:16'`, `transit_time '00:00'`, `detention '00:00'`, `delivery_dur 'NA'`,
`plant_vivo '18:56'`, `trip_closed_reason 'TRIP CLOSE BY GRN'`.

**What got stored per delivery** (`tta_trip_legs`), and the check against the timestamps:

| Column | Leg 1 (Dankuni) | Leg 2 (Calcutta) | Leg 3 (Calcutta) | How to prove it |
|---|---|---|---|---|
| close reason | DESTINATION REACHED | TRIP CLOSE BY GRN | DESTINATION REACHED | as sent |
| arrival `dt_trip_ata` | 24-10 11:37:04 | NULL (`NA`) | 24-10 11:37:04 | as sent |
| gate-out `dt_ata_out` | 24-10 15:08:16 | NULL | 24-10 15:08:16 | as sent |
| transit min | 1219 | 0 | 1219 | dept 23-10 15:18:06 → arrival 24-10 11:37:04 = 20 h 18 m 58 s = 1218.97 → eTrans rounds to 1219 |
| detention min | 211 | 0 | 211 | arrival 11:37:04 → gate-out 15:08:16 = 3 h 31 m = 211 |
| delivery delta min | −1661 | NULL | −1515 | ETA 25-10 15:18:06 − arrival = 27 h 41 m = 1661, early so negative (`parse_delivery_delta_min` `:230`). Leg 3's ETA is 12:51:41 → 25 h 15 m ≈ 1515 |
| plant time min | 1136 | 1136 | 146 | booking → departure: 18 h 55 m 54 s → `'18:56'` → 18×60+56 = 1136. Leg 3 booked 23-10 12:51:41 → 2 h 26 m = 146 |
| distance km | 296.32 | NULL | 296.32 | as sent |

**What we computed ourselves** (legacy `trips`, `trip_metrics.py`):

- `journey_metrics` (`trip_metrics.py:9`): duration = arrival − departure = **1218.97 min**; average speed =
  296.32 km ÷ (1218.97 / 60) h = **14.59 km/h**. Delivery 2 has no arrival, so both are NULL, not 0.
- `eta_outcome` (`trip_metrics.py:40`): arrival 24-10 11:37 ≤ ETA 25-10 15:18 → `eta_met = 1`, delay
  = max(0, arrival − ETA) = **0**.

There are two "transit" numbers for leg 1: eTrans's own 1219 (`tta_trip_legs.i_transit_time_min`) and
ours, 1218.97 (`trips.trip_duration_minutes`). They agree to the minute here. If a customer ever sees
them disagree, eTrans measured from a different start than `dept_date`.

**The trip header** (`tta_trips`), after `apply_trip_header_rule`:

- booking = earliest of the legs = 22-10 20:22:12 (`TRIP_HEADER_BOOKING=earliest`)
- closing = latest of the legs' close stamps {11:37:04, 15:08:16, 11:37:04} = **15:08:16, leg 2**, so the
  close reason is **TRIP CLOSE BY GRN** (`TRIP_HEADER_CLOSE=latest`), even though 2 of 3 deliveries reached.
- `dt_trip_ata` = **NULL**. The header rule does not set arrival, so it holds whatever the last record
  that arrived said, and that was leg 2 with `ata 'NA'`.

**GPS:** 2,681 pings, 22-10 20:22:54 → 24-10 15:07:16, inside the window booking 20:22:12 → closing
15:08:16. All four derived tables have a row for this trip, so the purge may delete its pings after 30 days.

**The run that loaded it:** run 63 (zonal, 25-10 20:31): eTrans returned 97 records for the window, 97
stored, 0 missing. It also built 181 more records from the recheck (278 blocks total), inserted 556,323
pings and ignored 457,141 duplicates, in 1,048 s.

### Things this trace exposed

1. **`raw_json` keeps only the last delivery.** It lives on `tta_trip_metrics`, one row per trip, so for a
   multi-drop trip the raw text of the other deliveries is overwritten. Legs 1 and 3 above can only be
   proved from the typed columns, not from what eTrans sent. Observed. Fix if you need per-delivery proof:
   add a `raw_json` column to `tta_trip_legs` and add it to `LEG_METRIC_COLS` (`tta_ingestion.py:675`).
2. **Placeholder zeros.** eTrans sends `00:00` transit and detention for many legs that never arrived;
   `clean` only nulls text like `NA`, so they are stored as 0. 415 of 4,834 legs have transit 0 and no
   arrival (all 250 "NEW TRIP FOUND" legs have detention 0). The KPI queries exclude them
   (`api/tta.py:210-212`, `drilldown_catalog.py:1066,1075`). Any new KPI on these columns must do the same.
3. **`tta_trips.dt_trip_ata` is last-record-wins** for multi-drop trips. 7 queries under `api/` and
   `services/` read `t.dt_trip_ata`. Whether that affects a KPI is for the KPI pass. Open.
4. **GPS is fetched once per delivery**, not once per trip: 3 requests for the same truck and roughly the
   same window here. That is most of the 457,141 ignored duplicates. Costs time, not correctness.

### Where to change things for a customer

The rule that keeps this sane: **the ETL stores what eTrans said, typed and cleaned. Judgements ("does a
0 count?", "is this trip on time?") belong in the KPI query.** Change things at the layer that owns the
decision.

| Customer asks | Change | Where |
|---|---|---|
| Fresher data | interval on the ETL screen (no deploy) | `tta_sync_config` in `app_settings` |
| Trips closing more than 12 days late are missing | raise `TMS_SYNC_RECHECK_DAYS` (one more request per extra day per run) | `settings.py:268` |
| Trip close reason should follow the last delivery, not the latest stamp | `TRIP_HEADER_CLOSE=last` | `settings.py:278`, `pick_header_legs` `tta_ingestion.py:696` |
| A new eTrans field on screen | add to `map_trip_row` / `map_metrics_row`, add the column (migration), add to `LEG_TRIP_COLS`/`LEG_METRIC_COLS` if per delivery, to `MUTABLE_LEG_COLS` if eTrans edits it after closing | `tta_ingestion.py:350,406,672`, `tta_api_sync.py:613` |
| eTrans changed a date or duration format | add the format to `_DATE_FORMATS` or fix `parse_duration_min`. The log says `Unparseable datetime` / `Unparseable duration` when it happens | `tta_ingestion.py:88,206` |
| Speed or journey time defined differently | `journey_metrics` / `eta_outcome`, then re-run the summaries | `trip_metrics.py:9,40` |
| Another entity / plant | entity ids on the ETL screen | `effective_entity_ids` in `tta_sync_config.py` |
| Keep GPS longer | `GPS_RETENTION_DAYS` (disk grows with every day kept) | `settings.py:100` |
| Local trips on the old dashboards | don't: the legacy tables have no scope column, so they can't be filtered | guard at `tta_ingestion.py:858` |

After any change to a mapper or parser: re-load the days you care about (every write is idempotent, so a
backfill over them is safe) and re-run `scripts/kpi_checks`.

### Differences between the two feeds

| | Zonal | Local |
|---|---|---|
| Request | one POST per entity, dates only | one POST for the account, date + time |
| Normalise | none | `normalize_local_trip` (`tta_local_adapter.py:54`): 7 renames, codes split off 4 names, `ata_time` = arrival and close |
| GPS window | booking → gate-out / arrival / closing | booking → arrival, else departure + transit (`local_gps_window` `tta_local_sync.py:109`) |
| Recheck | per departure day, 12 days | 24 h chunks, 168 h |
| Legacy mirror | yes | no |

### Check yourself

1. For trip 30328267, a customer says "you show this trip closed by GRN but my driver delivered". What do
   you show them, and which setting would change the header?
2. eTrans fixes leg 2 the next day: arrival 24-10 14:00, detention `01:08`, transit `22:42`. Which function
   notices, and what are the leg's new `i_detention_min` and `i_transit_time_min`?
3. You add `vehicle_capacity` to `map_metrics_row` only. Which table gets it, and what's wrong with that
   for a 3-drop trip?

<details><summary>Answers</summary>

1. The three legs: two reached at 11:37:04, leg 2 was closed by GRN at 15:08:16. The header takes the
   latest close stamp (`TRIP_HEADER_CLOSE=latest`); `first` or `last` picks by delivery order instead.
2. `changed_legs` in the next recheck: `dt_trip_ata` and `i_detention_min` differ from what's stored. The
   leg is rebuilt with detention 68 and transit 22×60+42 = 1362.
3. `tta_trip_metrics`, which is one row per trip, so it holds whichever delivery arrived last. Add it to
   `LEG_METRIC_COLS` too, so each delivery keeps its own value.

</details>

### What was read for this pass

`tta_api_sync.py` L1–1240 (full sync path), `tta_ingestion.py` (full), `tta_local_sync.py` (full),
`tta_local_adapter.py` (full), `trip_metrics.py` (full), `tta_sync_config.py` (full), `scheduler.py` L1–140,
`config/settings.py` ETL keys, `.env` and `.env.deploy.example`. Live DB: trip 30328267, `tta_sync_runs`
58–63, `app_settings` watermarks, `etl_missing_records`, leg counts by close reason.

**Not opened:** `etl_reconcile.RunRecon` internals, `etl_control`, `tms_auth.py`, the derive modules,
`refresh_summaries_incremental`.

**Seen in passing:** runs 60–62 on this machine (25-10 18:18–19:31) failed because the eTrans login
endpoint timed out; run 63 at 20:31 recovered zonal. Runs 64–69 on 26-10 (local from 08:59, zonal from
09:31) all finished `ok`. A run's `tta_sync_runs` row is written only when it finishes, so a run in
progress is invisible there — check the ETL Monitor for live runs.
