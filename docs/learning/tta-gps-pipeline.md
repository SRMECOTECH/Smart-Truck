# Learning notebook — the TTA + GPS pipeline

Companion to the interactive artifact **"Where the hours go"**. Diagrams are kept here as
Mermaid source so they are diffable and portable; the artifact renders them as hand-drawn SVG.

This file is **appended to, never overwritten** — one section per pass, so a later session
picks up where the last one stopped.

Scope agreed with the reader on 2026-08-27: **generation two only** (the `tta_*` subsystem —
live feed, GPS stream, derived analytics). Generation one (the 7.4M-row CSV, star schema and
the six `ml_service` models, documented in [../../README.md](../../README.md)) is out of scope
except where it still shows up as the "compat layer".

Prior art in this repo, not repeated here: [../../learning/LEARNING_GUIDE.md](../../learning/LEARNING_GUIDE.md).

---

## Pass 1 — Orient (2026-08-27)

### The problem, in one sentence

A shipper who owns neither the trucks nor the drivers has to prove **where the hours went**
on a late delivery, because the extra hours belong to different parties — its own loading
bay, the carrier's driver, the customer's dock — and each one carries a different invoice.

### The central mechanism

Five timestamps arrive on the trip record. They cut the continuous GPS stream into four
windows. Every screen in the application is a re-cut of that.

```mermaid
gantt
    title One trip, four analysed windows (illustrative durations)
    dateFormat  YYYY-MM-DD HH:mm
    axisFormat  %d %H:%M
    section Windows
    Pre-dispatch / Loading   :done,    w1, 2026-04-06 06:00, 9h
    Transit (line-haul)      :active,  w2, after w1, 40h
    Unloading / Detention    :crit,    w3, after w2, 6h
    Release to Closure       :         w4, after w3, 2h
```

| Window | Bounded by | Question it answers | Whose problem |
|---|---|---|---|
| Pre-dispatch / Loading | `dt_booking → dt_trip_start` | How long did our own plant sit on this load? | The consignor — itself |
| Transit | `dt_trip_start → dt_trip_ata` | Did the carrier drive it well, safely, on time? | The transporter |
| Unloading / Detention | `dt_trip_ata → dt_ata_out` | How long did the customer hold our truck? | The consignee |
| Release → Closure | `dt_ata_out → dt_trip_end` | How slow is our own paperwork? | Back office |

Source: [`backend/app/services/tta_analysis.py`](../../backend/app/services/tta_analysis.py) —
docstring L18–23, and the `defs` list at L203–208 that turns the same four windows into data.

### The nine domain nouns

```mermaid
mindmap
  root((Trip))
    Commercial parties
      Consignor
        ships it, pays for it
        also the tenant boundary
      Transporter
        hired carrier, graded on transit
      Consignee
        receives it, owns the unloading clock
    Given telemetry
      Vehicle
        truck plus its GPS box
      GPS ping
        lat, lng, speed, timestamp
        about 1000 per trip
    Manufactured by the code
      Waypoint
        a named place, discovered not configured
      Stop
        a standstill of 5 minutes or more
    Rollup
      Lane
        an origin-destination pair
```

The feed sends **trips and pings and nothing else**. `Waypoint` and `Stop` do not exist in
the source data — the pipeline invents them, and they are what the dashboard actually sells.
`tta_waypoints` is documented in the schema as "auto-discovered from GPS"
([`migrations/schema_tta.sql:176`](../../migrations/schema_tta.sql)); `Stop` comes out of
`_detect_stops` ([`tta_analysis.py:130`](../../backend/app/services/tta_analysis.py)).

### Data-science lessons from this pass

**1. The unit of analysis is the most expensive decision in the system.**
The obvious unit was "one row per trip". A trip-level table can say a delivery was late but
never *why*, because the cause is buried inside one duration number. This codebase picks the
**phase** instead — one trip becomes four rows of meaning. Detention leaderboards, plant-delay
analysis and transporter scorecards that separate "slow driver" from "slow customer" are all
downstream of that single choice.

**2. Missingness is a value, and `fillna(0)` is a lie.**
[`backend/app/services/trip_metrics.py`](../../backend/app/services/trip_metrics.py) is thirty
lines of arithmetic with a sixty-line post-mortem attached. Administrative closures
("NEW TRIP FOUND") landed in `dt_trip_end` for trips that never moved; measuring
`trip_end − trip_start` recorded a **936-minute run that never happened**, plus a matching
speed — and those values flowed into every route/driver/vehicle average *and into the duration
model's training labels*.

The rule that came out of it: return `None`, never `0`, when the answer is unknown. SQL's
`AVG()` skips `NULL`; a `0` would have been averaged in. `eta_outcome` applies the same rule
so an unknown outcome is never counted as "late" against a carrier. Both rules live in a pure
function with no I/O, and both have their own test file (`test_journey_metrics.py`,
`test_eta_outcome.py`).

> Transferable question for any dataset: **which of my zeroes are actually unknowns?**

**3. When N things differ only in their parameters, make them a list.**
The four windows are a list of four tuples, iterated once — not four functions or four
branches. A fifth window is one more line.

### Confidence register

| Claim | Confidence | Evidence |
|---|---|---|
| The lifecycle is split into exactly four analysed windows | **Observed** | `tta_analysis.py:18-23`, `:203-208` |
| Waypoints and stops are derived, not supplied | **Observed** | `schema_tta.sql:176`; `_detect_stops` at `tta_analysis.py:130` |
| Consignor is the tenant boundary for every query | **Observed** | `cnr_id` on every aggregate table; rollup convention at `schema_tta.sql:279-281` |
| The NULL-not-zero rule followed a real production incident | **Inferred** | The docstring cites a specific artefact and a specific number — written after being burned |
| Detention is contractually billable, hence the dedicated window | **Guess** | Standard in freight contracts and consistent with `i_detention_min`, but nothing in the repo states it |

### What was read for this pass

`README.md`, `backend/requirements.txt`, `ml_service/requirements.txt`,
`frontend/package.json`, `migrations/schema_tta.sql` (full), `backend/app/main.py` (full),
`backend/app/services/trip_metrics.py` (full), `backend/app/services/tta_analysis.py` (L1–210),
headers of `tta_ingestion.py` and `tta_api_sync.py`, `frontend/src/lib/constants.ts`,
`frontend/src/components/layout/Sidebar.tsx`, `docs/SYSTEM_DESIGN.md` (§1–2),
`docs/CHARTS.md` (intro), `learning/LEARNING_GUIDE.md`.

**Not yet opened:** the ~20 remaining `tta_*` services, any API route file, the drill-down
subsystem, hotspot clustering, weather correlation, any React page.

### Open questions the code could not answer

1. Is detention actually billed to the consignee in this deployment, or is the window
   diagnostic only?
2. What is the real ping cadence and per-trip ping count in production? The schema comment
   estimates ~1,000 rows/trip and ~3M/day, but that is a design-time estimate.
3. `tta_waypoints` has no consignor dimension — `docs/CHARTS.md` says waypoint-registry KPIs
   are therefore fleet-wide even under a tenant scope. Is that accepted permanently, or a
   known gap?

---

## Pass 2 — Shape (2026-08-27)

### Where data enters: three doors, one funnel

| Door | Trigger | Path |
|---|---|---|
| Scheduled pull | APScheduler, interval from DB config | `scheduler._job` → `tta_api_sync.run_sync` (`:383`) → `fetch_blocks` → `ingest_blocks` |
| HTTP | a person | `POST /tta/upload`, `POST /tta/ingest-path`, `POST /tta/sync/run`, `POST /tta/sync/backfill` |
| CLI | a person | `python -m backend.app.services.tta_ingestion <file>` |

All three converge on **one function**: `ingest_blocks(conn, blocks)`
([`tta_ingestion.py:588`](../../backend/app/services/tta_ingestion.py)). Each door's only job
is to produce the same intermediate shape — a *block*, `{vehicle, trip, gps}`.

```mermaid
flowchart LR
  TMS[Upstream TMS API]:::ext -->|trips + GPS JSON| SYNC[run_sync<br/>auth · window · watermark · run-lock]
  UP[POST /tta/upload]  -->|file| PARSE[parse_tta_text<br/>text or JSON to blocks]
  CLI[python -m ...ingestion] -->|path| PARSE
  SYNC -->|blocks| ING[[ingest_blocks<br/>the only write path]]
  PARSE -->|blocks| ING
  ING -->|upsert on i_trip_no| TRIP[(Trip layer)]
  ING -->|INSERT IGNORE on trip+device+ts| GPS[(GPS layer — heavy)]
  ING -->|_sync_legacy_trip| COMPAT[(Compat layer)]
  GPS -.scans every ping.-> JOBS[Refresh jobs<br/>own cadence]
  JOBS -->|rebuilds| PAT[(Pattern layer)]
  classDef ext fill:#eee,stroke:#999,color:#555;
```

The Pattern layer is **not** written by the ingest — a separate scheduled job scans the GPS
layer and rebuilds it (`tta_api_sync.run_waypoint_refresh:525`, scheduled in
`core/scheduler.py:256`). Keeping a minutes-long rebuild off the per-sync critical path is the
reason `ingest_blocks` takes a `refresh_waypoint_registry` flag at all.

### The three safety properties of the write path

**1. Idempotency, delegated to the database** (`tta_api_sync.py:8-12`)

| Table | Strategy | On re-run | Why |
|---|---|---|---|
| `tta_trips` | `ON DUPLICATE KEY UPDATE` | overwritten | a trip's status/timestamps genuinely change |
| `tta_trip_gps` | `INSERT IGNORE` on `uq_gps_ping (i_trip_no, s_device_id, dt_message)` | skipped | a GPS fix at an instant is immutable |

Two tables, two strategies — the difference states something about the *nature of the data*.
Mutable facts get upserted; immutable events get ignored. The GPS key is a **natural key**
(built from the data's own facts), not the auto-increment `id`, which would differ per insert.

**2. A watermark that refuses to advance on partial failure** (`tta_api_sync.py:407-412`, `:428-438`)

- The window deliberately **overlaps**: `window_start = watermark - lookback`. Late-arriving
  records would otherwise fall through the gap between two runs forever. Overlap is only free
  because idempotency made re-ingestion harmless — the two decisions are load-bearing for each
  other.
- If **any** trip's GPS fetch failed, the watermark is **held**, so the whole window is retried
  next run. Cost: repeated work, and an ever-widening window if the upstream stays broken.
  This is **completeness over liveness** — right for analytics, wrong for a live tracking screen.

**3. Memory as a first-class constraint** (`tta_api_sync.py:209-219`)

> "Fetching a 25-day window whole produced 22,723,069 ping dicts on 2026-08-26 and exhausted
> the machine."

No logic error — the code simply accumulated every result in a list before returning. Fix:
`iter_block_batches` is a **generator** that `yield`s one batch at a time, so peak memory is
bounded by `batch_size × pings-per-trip` instead of by the size of the request. The old
`fetch_blocks` was kept with a warning in its own docstring rather than deleted.

> Two questions to ask any pipeline: **what is peak memory a function of?** (if the answer
> includes "how much the user asked for", you have a machine-exhausting bug waiting) and
> **what happens if I run it twice?**

### Four storage layers, four lifetimes

| Layer | Tables | Size | Lifetime | Job |
|---|---|---|---|---|
| Trip | `consignors`, `tta_trips`, `tta_trip_metrics` | small | forever | the business record; `raw_json` means a field the schema forgot is never lost |
| GPS | `tta_trip_gps` | ~1,000 rows/trip | **rotates out** | the raw evidence; the only layer with retention (archive to `.jsonl.gz`, then batched delete — `db_maintenance.py`) |
| Pattern | `tta_waypoints`, `tta_waypoint_stats`, `gps_*_agg`, weather cache | small | rebuildable | pre-digested knowledge, cheap to query forever |
| Compat | `drivers`, `vehicles`, `locations`, `trips`, `*_summary` | small | mirrored | keeps the pre-TTA pages working; written by `_sync_legacy_trip` during ingest |

> **Derived data is disposable; raw data is not.** The Pattern layer rebuilds from GPS; GPS
> rebuilds from nothing. That asymmetry decides backup strategy and how nervous to be about a
> bug in each.

### Where data leaves — and three read strategies

98 HTTP endpoints across 15 router files, all under `/api/v1`. Quieter exits: `mysqldump` to
`backups/`, purged GPS archived as `.jsonl.gz`, and `logs/etl_events_<date>.jsonl` read back
by the ETL screen. One external egress worth knowing about: `llm_insights.py` posts computed
facts (never raw rows) to Azure OpenAI.

The interesting part is that the read side has **three engines, chosen by data volume**:

| Strategy | Used when | Where | Cost |
|---|---|---|---|
| Load it all into pandas, cache 60 s | dataset fits in RAM; many charts need the same rows | `tta_dashboard.load_df:126`, cache at `:91-92` | up to 60 s stale; memory grows with the table; per-process copy |
| Scan live, but bounded by an index | a request touches one entity's slice | `tta_analysis._load_bundle:46` | nothing — until someone drops the `WHERE i_trip_no` |
| Pre-aggregate on a schedule | fleet-wide over data too big to ever scan per request | `tta_network.refresh_network_aggregates` | staleness; storage; a job that can stop silently |

```mermaid
flowchart LR
  T[(Trip tables<br/>fits in RAM)] -->|every trip row| DF[load_df + pandas<br/>60 s TTL]
  G[(tta_trip_gps<br/>billions)] -->|~1000 pings, one trip| AN[tta_analysis<br/>bounded live scan]
  G -.scheduled rollup.-> AGG[(gps_*_agg<br/>a few thousand rows)]
  AGG -->|tiny rows| NET[tta_network]
  DF -->|KPI blocks| API[FastAPI · 98 endpoints]
  AN -->|analysis bundle| API
  NET -->|rollup rows| API
  API -->|JSON| UI[React app]
  UI -->|?consignor_id= on every call| API
```

> **Pre-aggregation trades freshness for speed, and adds a job that can fail silently.** The
> mitigation already in the schema is a `dt_refreshed` column on every aggregate table —
> surface it in the UI or you are one broken cron away from reporting stale numbers.

### Tenancy — one filter, applied 98 times

- **Client**: one axios interceptor attaches `consignor_id` to every request
  ([`frontend/src/services/api.ts:26-31`](../../frontend/src/services/api.ts)). Convenience,
  **not** a security control — anyone can strip the parameter.
- **Server**: scope resolved once as a FastAPI dependency (`consignor_scope`), spliced into SQL
  by two helpers ([`core/consignor.py:100-115`](../../backend/app/core/consignor.py)):
  - `base_clause` returns `('', [])` when unscoped — no filter, all rows.
  - `summary_clause` **always** emits a clause, because summary tables hold both per-consignor
    rows and a `cnr_id = 0` rollup row; omitting the filter would double-count.
- **Per-trip endpoints**: GPS/analysis tables carry no consignor column, so
  `enforce_tta_trip_scope` (`:118-132`) resolves the owner from `tta_trips.i_cnr_id` and raises
  **404, not 403** — 403 would confirm the trip exists and let a prober enumerate a
  competitor's trip volume.

**The one place the filter isn't:** `tta_waypoints` / `tta_waypoint_stats` have no consignor
column and are fleet-wide by construction. Known and handled — `docs/CHARTS.md` says
waypoint-registry drill-downs under a consignor scope return an explicit "not available for a
single consignor" message rather than another tenant's data. Refusing to answer beats
answering approximately. (Carry to Pass 4: deliberate trade or papered-over accident?)

### Module map — where to start reading

| Group | Owns | Open first |
|---|---|---|
| **Getting data in** | parsing, writing all four layers, idempotency | **`tta_ingestion.py`** — `ingest_blocks`, L588 |
| **Getting it on a schedule** | auth, windowing, watermark, batching, run history | **`tta_api_sync.py`** — `run_sync`, L383; auth in `tms_auth.py` |
| **The analysis engine** | one trip's ping stream → phases, stops, behaviour, cost | **`tta_analysis.py`** — whole file (Pass 3) |
| **Fleet-wide reporting** | every KPI/trend/scorecard on the Analytics suite | **`tta_dashboard.py`** — `load_df`, L126 |
| Derived registries | waypoint discovery; fleet-wide GPS rollups | `tta_waypoints.py`, `tta_network.py` |
| Specialist analyses | plant delay, pilferage hotspots, weather, geocoding | `tta_plant_delay.py` — disbelieves the provider's own metric and rebuilds it from GPS |
| Entity drill-downs | transporter / consignor / consignee / driver profiles | `transporter_insights.py` — aggregates the *same* pandas frame rather than re-deriving in SQL |
| Drill-down system | one declarative catalog making every KPI clickable | `drilldown_catalog.py` — read the two invariants in its docstring |
| Housekeeping | backup rotation, GPS retention purge, tablespace reclaim | `db_maintenance.py` |
| Cross-cutting | tenant scope, TTL cache, scheduler, SQL builders, bootstrap | `core/consignor.py`, `core/scheduler.py` |

### Confidence register

| Claim | Confidence | Evidence |
|---|---|---|
| All ingest paths converge on `ingest_blocks` | **Observed** | `tta_api_sync.py:423,652`; `tta_ingestion.py:711` (`ingest_tta_file`); API routes in `api/tta.py` |
| Idempotency is enforced by DB keys, not app bookkeeping | **Observed** | `_upsert` at `tta_ingestion.py:577`; `INSERT IGNORE` at `:650`; `uq_gps_ping` in `schema_tta.sql:266` |
| The watermark is held on partial GPS failure | **Observed** | `tta_api_sync.py:433-438` |
| The 22.7M-dict OOM happened on 2026-08-26 | **Observed** | dated in the `iter_block_batches` docstring, `:213-215` |
| The waypoint registry being fleet-wide was a deliberate trade | **Guess** | schema comment "reusable by route analysis, driver analysis, ETA models" reads that way; no ADR found. Resolve in Pass 4. |

### What was read for this pass

All 25 `backend/app/services/*.py` docstrings; `tta_api_sync.py` (full),
`core/consignor.py` (full), `core/scheduler.py` (full), `tta_ingestion.py:588-710`,
`tta_dashboard.py:126-225`, all `backend/app/api/*.py` route decorators,
`frontend/src/services/api.ts:1-45`, `core/*.py` headers.

**Still not opened:** `tta_analysis.py` beyond L210, `tta_waypoints.py`, `tta_network.py`
bodies, `tta_hotspots*.py`, `tta_plant_delay.py`, `db_maintenance.py` body, any React page,
any `ml_service` file.

### Open questions from this pass

1. Is there a lifecycle for the **Compat layer** if the legacy pages are ever retired, or does
   `_sync_legacy_trip` run forever?
2. `load_df` caches per process. With more than one uvicorn worker, do two requests see
   different 60-second snapshots — and does anything depend on them agreeing?
3. Nothing found that alerts when `refresh_network_aggregates` stops running. Is staleness
   surfaced anywhere in the UI, or only in `dt_refreshed`?

---

## Pass 3 — Trace (2026-08-27)

Traced operation: **`GET /api/v1/tta/trips/{trip_no}/analysis`** — one click on the trip
analysis page. Four SQL queries total, then ~600 lines of arithmetic over one in-memory list.

```mermaid
sequenceDiagram
  autonumber
  participant UI as React page
  participant R as FastAPI route (api/tta.py:284)
  participant G as enforce_tta_trip_scope
  participant B as build_trip_analysis (:559)
  participant L as _load_bundle (:46)
  participant DB as MySQL
  UI->>R: GET /tta/trips/28844885/analysis
  Note over R: Depends() already resolved<br/>trip_no, ConsignorScope, connection
  R->>G: enforce_tta_trip_scope(scope, trip_no)
  G->>DB: SELECT i_cnr_id FROM tta_trips WHERE i_trip_no = %s
  DB-->>G: owner id
  R->>B: build_trip_analysis(conn, trip_no)
  B->>L: _load_bundle()
  L->>DB: 3 queries — trip, metrics, pings ORDER BY dt_message
  DB-->>L: ~1,000 ping rows
  Note over L: compute gap_min for every ping
  Note over B: 7 section builders over that one list
  B-->>R: nested dict
  R-->>UI: 200 JSON
  alt trip missing OR another consignor's
    G-->>UI: 404 (never 403 — 403 confirms existence)
  end
  alt build_trip_analysis returns None
    B-->>UI: 404
  end
```

### The step-by-step, with the transferable idea in each

**1–3. The route is almost empty** (`api/tta.py:284-293`). Four lines: guard, delegate,
translate `None` → 404, return. `trip_no` parsing, tenant-scope resolution and the DB
connection all happen in the `Depends(...)` declarations before the body runs — FastAPI's
**dependency injection**. A thin route layer means the logic is testable without HTTP.

**5–6. Three queries** (`tta_analysis.py:46-62`). The GPS query names its 12 columns rather
than `SELECT *`; `ORDER BY dt_message` is load-bearing (every downstream algorithm assumes time
order) and the composite index `idx_gps_trip_time (i_trip_no, dt_message)` satisfies filter and
sort in one pass; `metrics.pop("raw_json")` keeps the schema-on-read hedge out of the response.

**7. `gap_min` — the first derived field** (`:64-83`)

```python
gap_min = 0.0
if prev_ts is not None:
    gap_min = min((ts - prev_ts).total_seconds() / 60.0, GAP_CAP_MIN)
```

**Gap attribution.** GPS is irregular, so "how long does this ping represent?" has to be
answered by you, not by the data. The cap means no ping can ever represent more than 15 min —
a device dark for 3 h is not billed as 3 h of anything. The first ping gets `0.0`, not
time-since-trip-start: the same refusal-to-invent as the `None`-not-zero rule in Pass 1.

> Three usual rules for irregular series: charge the gap to the **earlier** sample, the
> **later** one, or **split** it. None is correct — the truth is unobservable. Pick one, write
> down why, apply it everywhere. Same problem in clickstream sessionisation, machine-state
> logs, patient monitors.

**8a. The temporal join, four lines** (`:101-104`)

```python
def _slice(pings, start, end):
    """Pings within [start, end) — open-ended when a bound is missing."""
    return [p for p in pings
            if (start is None or p["ts"] >= start) and (end is None or p["ts"] < end)]
```

**Half-open interval** `[start, end)` so a boundary ping belongs to exactly one window and
phases never double-count. A missing bound means "unbounded", not "no rows" — which is what
lets a trip without an ATA still be analysed. This is an **as-of / range join**: pandas
`merge_asof`, SQL `BETWEEN` on a window table, Spark interval join. Written as a list
comprehension only because the list is ~1,000 rows already in memory.

**8b. Splitting attributed time by state** (`:113-123`). Distance is
`max(cdist) - min(cdist)` — the **cumulative odometer** — not a sum of per-ping `i_dist`.
Summing deltas loses missing segments silently; a monotonic counter cannot lose them.
*On a lossy stream, prefer a monotonic counter to a sum of increments.*

**8c. Run-length encoding** (`:131-148`). Consecutive stopped pings collapse into one stop
event; runs under 5 min are dropped. The `if block:` **after** the loop is the off-by-one
everyone gets wrong first time — without it, a trip ending mid-stop loses its final halt,
which is usually the detention at the customer.

**8d. Classification — where data becomes a management insight** (`:163-189`). Business
windows are tested **first** (a halt inside the destination window is detention, regardless of
duration or hour); only unclaimed stops fall through to the time-of-day taxonomy. The function
returns the **rule that fired** alongside the label, so the UI can justify the call.

> **Known context beats inference.** And: when a prediction feeds a *negotiation, a bill or a
> regulation*, a transparent rule beats an accurate model. When it feeds an internal decision
> made at volume, the trade flips. This codebase does both, and the choice tracks that line.

**8e. Four windows, one loop** (`:210-226`). Negative duration → clamp to 0 **and** attach a
human-readable `anomaly` string that travels to the screen. *The third option between "crash"
and "pretend it's fine" is "record it as known-bad and keep going".* Note `share_pct` divides
by `total_known`, not by elapsed trip time — so "detention was 40%" means "40% of the part we
could measure".

**8f. The driving score is a formula, not a model** (`:362-367`)

```python
score = max(0.0, min(100.0, 100 - over_pct * 1.5 - harsh_per_100 * 4 - night_pct * 0.2))
```

`max(…, 1)` in every denominator is division-by-zero defence. The weights are somebody's
opinion written as three numbers — **unvalidated, and unvalidatable**, because there is no
ground-truth "driving quality" column to correlate against. And the confounding trap: night
driving costs points, but long-haul lanes are dispatched to arrive at dawn, so those drivers
drive at night by *assignment*. A low score may be measuring the route. The honest fix is
within-lane comparison.

### Two findings worth verifying

1. **Stop duration is uncapped; stopped-minutes are capped.** `_detect_stops` uses raw
   `(end - start)` (`:145-146`); `_gps_stats` sums capped `gap_min` (`:113-114`). A night halt
   with a sleeping device reads as a 405-minute stop *and* 15 stopped minutes in the same
   response. Defensible and probably deliberate — the truck demonstrably didn't move, but
   unattributed time shouldn't inflate utilisation. Worth confirming it is intentional.
2. **`_detect_stops` never checks that a run stayed in one place.** It only tests
   `not moving` on both ends. A device that died stopped in Jamshedpur and woke 300 km later,
   also stopped, would report one continuous halt at the median of two distant points.
   *Inferred* — not checked against real data. A same-position check using the already-present
   `i_cdist` would settle it cheaply.
3. **No implied-speed sanity check in `tta_analysis.py`.** 180 km against 15 moving minutes
   implies 720 km/h and nothing flags it. `tta_dashboard.load_df` does exactly this check for
   its own `avg_speed_kmph` at `:166-169` — the idea exists in the codebase but has not been
   carried across to the per-trip engine.

### Graceful degradation — the zero-ping path

| Builder | With zero pings | Consequence |
|---|---|---|
| `_gps_stats` | zeros + `has_gps: False` | UI can render "no GPS" instead of a misleading 0 km |
| `_build_speed_section` | `{"zones": {}, "histogram": [], …}` | charts render empty, don't throw |
| `_build_driving_section` | `{}` | `driving.get("score")` → `None`, not `0` |
| `_build_phases` | durations still computed from timestamps | lifecycle still shown; only GPS columns empty |

Still a 200 with a correctly-shaped, thinner bundle. Same instinct as Pass 1: *absent is a
value; zero is a different value.*

### The contrasting trace — one ping getting written

| # | What happens | Where |
|---|---|---|
| 1 | APScheduler fires; `max_instances=1`, `coalesce=True` drop a tick if the last is still running | `core/scheduler.py:240-251` |
| 2 | `run_sync` takes a non-blocking lock, returns `already_running` rather than queueing | `tta_api_sync.py:389` |
| 3 | Window = watermark − lookback; one cheap POST per entity for trip headers only | `:407-412`, `_collect_trips:171` |
| 4 | GPS fetched **per trip, in parallel** via a thread pool (network waits, not computation) | `_build_batch:187` |
| 5 | Each ping mapped to a row — the motion flag derived **here, at write time** | `map_gps_row:377` |
| 6 | Batched `INSERT IGNORE` 2,000 at a time; ping count recomputed authoritatively; commit per block | `ingest_blocks:645-673` |

The hinge between the two traces (`tta_ingestion.py:182-190`):

```python
def parse_status(status):
    """'Moving 51 km/h' -> (1, 51) ; 'Stopped' -> (0, None)."""
```

The feed sends a human string. It is parsed **once, on write**, into `is_moving` +
`i_status_speed_kmph`. Everything the read path does afterwards is reading that boolean.
**Price:** the rule is frozen into millions of rows — changing what "moving" means requires a
re-derivation, not a deploy. That is the standing **derive-on-write** trade; **derive-on-read**
is trivially changeable and runs the regex on a billion rows every page view.

| | Read trace | Write trace |
|---|---|---|
| Triggered by | a person clicking | a clock |
| Someone waiting? | yes — must be fast | no — must be complete |
| Scope | one trip, bounded by an index | everything in a time window |
| Failure response | 404 / degrade to empty section | hold the watermark, retry the window |
| Concurrency | many at once, stateless | exactly one, enforced twice |
| Idempotent? | trivially (writes nothing) | deliberately (DB keys) |

> Read paths optimise for **latency** and may answer partially. Write paths optimise for
> **completeness** and may take as long as they need. Most data-team design arguments are
> someone applying one path's instincts to the other.

### Confidence register

| Claim | Confidence | Evidence |
|---|---|---|
| Four SQL queries serve the whole analysis page | **Observed** | one in `enforce_tta_trip_scope`, three in `_load_bundle:46-62` |
| Stop duration uncapped while `stopped_min` is capped | **Observed** | `:145-146` vs `:113-114` |
| The uncapped/capped split is deliberate rather than a bug | **Inferred** | consistent with the "don't attribute unknown time" instinct elsewhere; no comment states it |
| A stop run is not position-checked | **Observed (code)** / **Guess (impact)** | `_detect_stops:131-160` tests only `moving`; whether the pattern occurs in real data is unverified |
| Driving-score weights were never validated against outcomes | **Inferred** | no ground-truth column exists anywhere in the schema to validate against |

### What was read for this pass

`tta_analysis.py` (full, 617 lines), `api/tta.py:232-320`, `tta_ingestion.py:182-190, 377-406`,
plus everything from Passes 1–2.

**Still not opened:** `_build_waypoint_section` / `_build_progress_section` bodies (`:418-530`),
`tta_waypoints.py`, `tta_network.py`, `tta_hotspots*.py`, `tta_plant_delay.py`, any React page,
any `ml_service` file.

### Open questions from this pass

1. Is the uncapped-stop / capped-minutes asymmetry documented anywhere, or folklore?
2. Do the transporter scorecards compare drivers **within a lane** or against the whole fleet?
   (Determines whether the confounding trap above is live.)
3. Would a same-position check on stop runs change any real numbers, or is the pattern absent
   in practice?

---

## Pass 4 — Decisions (2026-08-27)

Reverse ADRs: what was chosen, what else was realistically available, **what it costs**, and
the symptom that revokes it. Evidence source is named on each — this repo has real design
documents, so most of this is reporting rather than archaeology.

### The one with a paper trail — and the meta-lesson

`docs/superpowers/specs/2026-08-26-etl-worker-process-design.md` is marked **REJECTED** and
kept in the repo. After the 22.7M-ping run killed the box, the obvious fix was proposed — move
the ETL to its own process. A five-agent refute panel killed 4 of its 5 load-bearing claims:

```mermaid
flowchart TD
  P[Sync starved the API and killed the box<br/>22,723,069 pings · dashboard 400s · /health timed out]
  P -->|obvious fix| A[Move the ETL to its own process]
  P -->|chosen| B[Bound the window instead<br/>day chunks, watermark per chunk]
  A --> A1["REFUTED ×4:<br/>· co-location wasn't the cause — two processes<br/>&nbsp;&nbsp;were interleaving one log file<br/>· memory was the killer; a split relocates it<br/>· the proposed cross-process lock fails OPEN<br/>· PUT /settings would spawn a 2nd scheduler"]
  B --> B1["Cost:<br/>· API and ETL still share one process and one fate<br/>· a heavy chunk still competes for the same GIL<br/>· isolation deferred, not achieved"]
  classDef rejected fill:#eee,stroke:#999,color:#888;
  class A,A1 rejected
```

The killer detail: the log that "proved" the scheduler was starving the API contained **104,199
NUL bytes** — the signature of two processes appending to one file with independent offsets.
The slow timings and the healthy ones came from *different processes*. **The measurement that
justified the whole design was an artefact of the measuring.**

> Before accepting a diagnosis, ask *what measurement produced it, and could that measurement
> be lying?* And **keep rejected designs** — in six months someone proposes this again, and the
> document is the answer.

Both specs in that folder record the same process: propose, then have independent reviewers try
to **refute** each load-bearing claim, build only what survives. The approved one reads
*"Survived a 5-agent refute panel — 4 of 5 original claims were refuted and the design was
reworked."* Both documents lost most of their argument and both were better for it. Two
copyable details: reviewers were told to **refute**, not review (a reviewer asked for an
opinion produces agreement; one asked to break something produces evidence), and the rejected
document was kept rather than deleted.

### The eight records

| # | Decision | Evidence | The cost, in one line |
|---|---|---|---|
| 1 | **Raw SQL, not the installed ORM** | Observed — `models/orm.py` has full SQLAlchemy models, **nothing imports it** | No compile-time safety on a rename; the tenant filter is a discipline, not enforced; a dead `orm.py` that misleads the next reader |
| 2 | **Multi-tenancy with no auth** | Observed — `core/consignor.py:3` says *"multi-tenant by consignor, no auth"* | Anyone reaching the API reads any consignor by editing a URL. Every guard is doing tenant *routing*, not tenant *security* |
| 3 | **Scheduler inside the API process** | Documented — the rejected spec; `main.py:31-44` | ETL and API share one interpreter, heap and memory ceiling. A big enough fetch takes the API down — not hypothetical |
| 4 | **Idempotency via DB unique keys** | Documented — `SYSTEM_DESIGN.md` §3.1 | Unique-index write amplification on a table growing millions of rows/day; `INSERT IGNORE` swallows *every* error, not just duplicates |
| 5 | **Store patterns, compute reports** | Documented — `SYSTEM_DESIGN.md` §3.4 | 600 lines of Python re-run on every view of the same immutable trip; trip page is live while network page can be days old, and no chart says so |
| 6 | **Whole trip table into pandas, in-process** | Observed — `tta_dashboard.py` docstring | Memory grows with the trip table inside the web process; per-process cache means two workers can be 60 s out of step; "data volume is modest" has an expiry date |
| 7 | **Keep the compat layer** | Documented — `SYSTEM_DESIGN.md` §3.6 | Every trip stored twice under two vocabularies with two derivation paths that must agree; every future dev learns both schemas |
| 8 | **Percentile-rank carrier scores** | Observed — `transporter_insights.py:31-45`, `_scorecard:116-137` | Relative, so the fleet can never "improve"; **not lane-normalised**; `min_trips=3` is a very low bar for a percentile |

Full "what else was on the table / why this / wrong when" for each is in the artifact.

### Decision 2 — the seam that makes it defensible

The docstring answers its own objection: *"Adding auth / user→consignor mapping later means
changing only how the scope is **resolved**, not every query."* One function,
`resolve_consignor`, is the entire change surface. That is a deliberate design decision, not an
omission — but nothing in the repo records the *business event* that revokes it.

### Decision 6 — the real reason is correctness, not speed

Read the last clause: *"it keeps every figure's logic in one place."* When forty charts each
write their own SQL, one KPI drifts into forty slightly different definitions. One derived
frame means `transit_hours` is defined exactly once — and `transporter_insights.py` aggregates
that same frame rather than re-deriving anything.

### Decision 8 — answers the Pass 3 lane question

**The scorecard is fleet-wide percentile rank, NOT lane-normalised.** So the confounding flagged
in Pass 3 is live: a carrier running only mountain routes is compared directly with one running
motorways. Testable today by scoring within lanes and comparing the ranking.

Two details worth stealing anyway:

```python
pct = vals.rank(pct=True, ascending=not lower_better)
pct = pct.fillna(0.5)   # a carrier missing the metric sits mid-pack
```

- **Percentile rank as the normaliser.** You cannot add hours to percentages to counts — but
  you can add *ranks*. One catastrophic 400-hour detention moves one rank position instead of
  destroying the scale for everyone.
- **`fillna(0.5)` vs Pass 1's NULL-not-zero rule.** Both are right. In an *average*, `0` is a
  real value that drags the mean, so unknown must be `NULL`. In a *percentile rank*, `0.5` is
  literally "no information", so it is the honest fill and `0` would penalise missing data.
  **The correct treatment of a gap depends on the arithmetic it is about to enter.**
- **The shrinking denominator** (`:125-131`): an axis with fewer than two comparable values is
  dropped and the weight denominator shrinks with it, so a metric nobody reports does not
  quietly drag every carrier down. Most weighted-score implementations get this wrong.

### The pattern across all eight

Almost every decision here **buys simplicity now and pays in coupling later** — one process,
one database, one pandas frame, one funnel, no auth. Each is right for a system built and
understood by a small number of people, and each has an identifiable event that ends it.

Six of the eight have that event visible in a comment or a doc. The two that don't are
**the tenancy model** and **the "data volume is modest" assumption** — those are the two worth
writing down.

### What was read for this pass

`docs/superpowers/specs/2026-08-26-etl-worker-process-design.md`,
`docs/superpowers/specs/2026-08-26-etl-consignor-config-design.md`,
`docs/SYSTEM_DESIGN.md` §2–4, `backend/app/models/orm.py`,
`backend/app/services/transporter_insights.py:24-142`, plus
`git log --follow --diff-filter=A` and `git show --stat` on the key files.

Evidence-hierarchy note: decisions 3, 4, 5 and 7 rest on **written design docs** (the most
reliable tier). Decisions 1, 2, 6 and 8 rest on **module docstrings and the shape of the code**
— one tier lower, but all four docstrings state their rationale explicitly, which is unusual.

### Open questions from this pass

1. Is there a written record anywhere of the business condition that requires auth to be added?
2. `refresh_summaries_incremental` (compat layer) and the TTA frame derive some of the same
   figures independently. Has anyone diffed them?
3. Would lane-normalised carrier scores change the current ranking? One afternoon's work to
   find out, and it settles decision 8's main cost.

---

## Pass 5 — Idioms (2026-08-27)

The transferable techniques, each taught twice in the artifact (real lines + a ten-line toy
with the freight vocabulary stripped out). Condensed here.

### Python mechanics in play

| Idiom | Where | The point |
|---|---|---|
| **Generator** (`yield`) | `iter_block_batches`, `tta_api_sync.py:221-231` | Peak memory becomes a function of *batch size*, not request size. The 22.7M-dict fix. |
| **Frozen dataclass** | `ConsignorScope`, `consignor.py:33-50` | Immutable — nothing downstream can rewrite a security decision. `active` is a `@property`, derived not stored, so the two can't drift. |
| **Context manager** | every `with conn.cursor()` | The point is the implicit `finally`. A leaked cursor on an error path kills a service 20 min after the bug, somewhere unrelated. |
| **`setdefault` + tuple key** | `heat.setdefault((dow, h), ...)`, `tta_analysis.py:333-338` | A 2-D pivot in one pass with a plain dict — no pandas, no `GROUP BY`, no second loop. |

### Structural patterns

**Configuration as data** — appears in four unrelated places, which is how you know it's real:
the four lifecycle windows (`tta_analysis.py:203`), the five scorecard axes
(`transporter_insights.py:34`), the masking radii, and the whole `DrillSpec` catalog
(`drilldown_catalog.py:104`). Test: *can you add the fifth case without touching the consumer?*
The catalog takes it furthest — it's exposed over HTTP at `/drilldown/catalog`, so
**configuration as data becomes an API for free; configuration as code never can.**

**Pure core, impure shell** — `trip_metrics.py` declares "No I/O" in line 3. That's why 19 tests
can pin down 50 lines in milliseconds with no database, no fixtures, no mocking.

### Data-science techniques (new in this pass)

**Change the unit of analysis to kill false positives.** From
`tta_hotspot_clusters.py:5-9`:

> Per-trip anomaly detection asks "was this stop suspicious?", which drowns in false positives
> because any single stop has a hundred innocent explanations. Aggregating by LOCATION asks
> "why does this coordinate attract stops?" — **and coordinates don't have excuses.**

Same lever as Pass 1's phase-instead-of-trip choice. When a detector is too noisy, try changing
the unit *before* tuning thresholds or reaching for a better model. Also: fraud per-merchant vs
per-transaction; flaky tests per-test vs per-run; bots per-IP vs per-request.

**DBSCAN, and why it fits this data** (`_dbscan`, `tta_hotspot_clusters.py:317`). Three
questions that pick the algorithm:

1. *Do I know how many groups there are?* No — that's the question. k-means needs it as input.
2. *Are the groups round?* No — stop clusters follow roads, long and thin. k-means carves convex cells.
3. *Is "belongs to nothing" a valid answer?* Here it's the answer for most stops. Density
   clustering has noise as a first-class output; k-means cannot say it.

Implementation is hand-written with a grid index, because adding sklearn + scipy for one
fixed-`eps` call was judged a poor trade. Legitimate for a well-specified ~40-line algorithm;
terrible for anything a maintained library would give you.

**Sum, not product** (`:28-37`) — measured against the real corpus:

> The obvious formulation is vehicles × carriers × night_share × dwell. Measured against this
> corpus that is actively wrong: the strongest multi-carrier sites here run 0-21% night share,
> so a product would multiply them to exactly zero and drop the best candidates off the report.

A product is an **and** (every term must be non-zero); a weighted sum is an **or**. The choice
is a claim about whether your signals are jointly necessary — and here somebody *checked*.
Per-term contributions are stored so a rank is always explainable.

**Mark, don't delete** (`:16-20`) — masked stops are flagged on the row, never removed, because
"an investigator must be able to see what was filtered and why". And investigator verdicts are
keyed on **coordinates, not cluster ids**, so a rebuild cannot orphan a human's conclusion.
*Human judgements must be keyed to facts about the world, not to artefacts of your last run.*

### Two ML mistakes visible in six lines (legacy CSV-era model)

`ml_service/app/models/eta_predictor.py` — outside the TTA spine, but the most valuable ML
lesson in the repo.

1. **Target leakage** (`:51-69`). `route_avg_duration` comes from `route_summary`, which is
   `AVG(trip_duration_minutes)` over every trip on that lane — including this training row and
   including trips that happened *after* it. The label is one of the values averaged into a
   feature. On a lane with one trip, the feature **is** the label.
2. **Random split on time-ordered data** (`:134-136`). `train_test_split(..., random_state=42)`
   shuffles, so the test set contains trips from *before* the training trips. The model is
   scored on interpolating a period it has seen; in production it only predicts forward, across
   drift in traffic, fuel price, customer mix and fleet.

> **Two questions to ask any model before believing it:** *Would this feature have been
> available, with this value, at prediction time?* and *Does my split respect time?*
> Fix for #1 is the Pass-3 temporal join pointed at the training set — compute history features
> *as of* each row's own timestamp. Fix for #2 is `TimeSeriesSplit`.

*Observed in code; impact not measured. On lanes with thousands of trips the leakage may be
small — but the mechanism is real and it is exactly what produces a model that tests at 92%
and disappoints in production.*

### How this codebase tests

62 tests in 4 files — and **19 of them cover two functions totalling 50 lines**: the ones whose
failure contaminated every route average, every driver average, and a model's training labels.
Coverage is allocated by *consequence*, not by line count.

| Technique | Pins down | Where |
|---|---|---|
| Pure-rule tests | every branch, in ms, no fixtures | `test_journey_metrics.py:27-56` |
| **A regex over the source** | that a *bug pattern* cannot reappear anywhere | `:67-95` |
| Live API invariant + skip fixture | that the rule holds in the real DB, skipping cleanly without one | `:109-115`, `conftest.py` |
| Cross-implementation agreement | that the vectorised path and the scalar rule agree exactly | `:122-145` |

The regex test is the unusual one — it asserts on the *text* of the codebase because the same
bug had appeared in three different dialects across four ingestion paths. A behavioural test
catches it only where a test happens to exercise it; a regex catches it in a file nobody
thought to test, including one written next year. Note the care: comment lines excluded, and
the tests directory excluded because that file quotes the anti-pattern to describe it.

Worth doing when: the rule is invisible in any single function's behaviour, violations are
cheap to spot textually, and the mistake has already been made more than once. Not worth doing
when a linter or the type system already catches it.

### The whole thing in one page

| Technique | One-line version |
|---|---|
| Unit of analysis | Decide what one row means first; it bounds everything you can ever say |
| Missingness as a value | Unknown ≠ zero; which fill is right depends on the arithmetic it enters |
| Gap attribution | Irregular samples need a duration rule — pick one, cap it, write down why |
| Temporal join | Stream against event windows; half-open intervals so nothing double-counts |
| Run-length encoding | Collapse consecutive equal values into events; remember the run that never closes |
| Monotonic over deltas | On a lossy stream, read the odometer rather than summing the trips |
| Idempotency by natural key | Let the DB enforce "seen already"; never keep your own list |
| Watermarks with overlap | Re-fetch a margin; hold the mark on partial failure |
| Bounded memory | Peak memory a function of batch size, never of the request |
| Read strategy by volume | Cache, bound, or pre-aggregate — the data decides, not taste |
| Percentile-rank composites | Ranks make incommensurable units addable; they can also never improve |
| Sum, not product | A product is an *and* and one zero kills it; check against real data |
| Mark, don't delete | Record what you filtered and why |
| Leakage & temporal splits | Available at prediction time? Does the split respect time? |
| Confounding | Compare like with like before blaming the actor |

### The exercise

Pick one trip. In a notebook, **without importing anything from this repo**, reconstruct its
analysis from `tta_trips` + `tta_trip_gps`: compute `gap_min` with a cap, write your own
`_slice`, cut into four windows, sum moving/stopped per window, run-length-encode the stopped
pings into events ≥ 5 min, classify each by window. Then call
`/api/v1/tta/trips/<n>/analysis` and diff.

The learning is entirely in the disagreements:
- stopped minutes differ → you found the gap cap or the half-open interval
- stop count differs → you found the run that never closes
- longest stop differs → you found the capped-vs-uncapped subtlety from Pass 3

Starting points already in the repo: `learning/01_hands_on_trip_analysis.ipynb`,
`learning/sql_exercises.sql`.

### What was read for this pass

`backend/app/tests/*` (all four files + conftest), `tta_hotspot_clusters.py:1-60, 314-360`,
`tta_hotspots.py` docstring, `drilldown_catalog.py:20-60, 104`,
`ml_service/app/features/feature_engineering.py:1-70`,
`ml_service/app/models/eta_predictor.py:40-69, 128-146`.

**Never opened across all five passes:** `tta_waypoints.py` and `tta_network.py` bodies,
`tta_plant_delay.py`, `tta_weather.py`, `llm_insights.py`, `db_maintenance.py` body,
`_build_waypoint_section` / `_build_progress_section` (`tta_analysis.py:418-530`), every React
page, and 9 of the 11 `ml_service` models. An honest map with blank regions.

---

## Where to go next

1. **Verify the three Pass-3 findings** against real data (uncapped stops, position-unchecked
   runs, missing implied-speed sanity check).
2. **Score carriers within lanes** and diff the ranking against the current fleet-wide one —
   one afternoon, and it settles decision 8's main cost.
3. **Write down the two undocumented revocation events** from Pass 4: what business condition
   requires auth, and what data volume ends "data volume is modest".
4. **Do the Pass-5 exercise** before reading anything else.

<!-- End of the five passes. Append future sessions below. -->
