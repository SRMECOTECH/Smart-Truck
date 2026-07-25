# Learning Data Engineering & Data Science with Smart-Truck

> A study guide that uses **this repository** as the textbook. Every concept below points
> at real code you can open, run, and modify. Work through it top-to-bottom, or jump to
> the section you want.
>
> **Companion files in this folder:**
> - `01_hands_on_trip_analysis.ipynb` — runnable notebook (Section 2 & 3 hands-on)
> - `sql_exercises.sql` — SQL modeling drills (Section 4 hands-on)

---

## The one idea to take away

You noticed something sharp: **two datasets, but dozens of insights.** That is not luck —
it is the single most important pattern in applied data engineering:

> You have data of **two different shapes**, and you **overlay a continuous stream onto
> discrete events**.

| Dataset | Shape | Granularity | In this repo |
|---------|-------|-------------|--------------|
| **Trips** | *events* | 1 row per trip | `tta_trips` — booking, start, ata, ata_out, end, ETA, origin, destination |
| **GPS pings** | *time-series* | thousands of rows per trip | `tta_trip_gps` — `(dt_message, d_lat, d_long, i_speed)` |

Neither is interesting alone. The value appears when you **slice the GPS stream by the
trip's time windows**. That single operation is the seed everything else grows from.

The same shape shows up everywhere once you learn to see it:
- bank *transactions* + account *balance snapshots*
- web *page-views* + *session* boundaries
- factory *sensor readings* + machine *run-cycles*
- heart-rate *stream* + workout *start/stop*

Master it here → reuse it for the rest of your career. In data-engineering vocabulary this
is a **temporal join** (a.k.a. *as-of join* / *range join*).

---

## Section 1 — The map: what each folder teaches

```
Smart-Truck/
├── backend/app/services/
│   ├── tta_analysis.py      ← ⭐ THE ENGINE. Stream → insights. Read this most.
│   ├── tta_geo.py           ← offline geocoding (lookup tables as a technique)
│   ├── tta_network.py       ← graph analytics (routes as a network)
│   └── tta_plant_delay.py   ← cohort/aggregation analysis
├── ml_service/app/
│   ├── features/feature_engineering.py  ← ⭐ bridge from engineering → science
│   └── models/              ← 10 model files (ETA, anomaly, forecast, …)
├── migrations/
│   ├── schema.sql           ← the star schema (dimensional modeling)
│   └── schema_tta.sql       ← the TTA fact/gps tables
├── logs/etl_events_*.jsonl  ← the ingestion audit trail (observability)
└── learning/                ← you are here
```

The **six canonical stages of a data pipeline**, and where each lives:

| Stage | Plain meaning | Where in repo |
|-------|--------------|---------------|
| 1. **Ingestion** | pull raw data from source, land as-is | `services/tta_api_sync.py`, `tta_ingestion.py` |
| 2. **Modeling** | split into dimensions + facts (star schema) | `migrations/schema.sql` |
| 3. **Cleaning** | fix nulls, compute derived columns | ETL PASS 2 (README), `avg_speed_kmph`, `eta_met` |
| 4. **Aggregation** | pre-roll facts into summary tables | `driver_summary`, `route_summary`, `route_time_patterns` |
| 5. **Feature engineering** | columns → model-ready signals | `ml_service/.../feature_engineering.py` |
| 6. **Serving** | expose via API for apps + ML | `backend/app/api/`, `ml_service/` |

> **Mental model:** stages 1–4 are **data engineering** (get trustworthy, fast-to-query
> data). Stages 5–6 lean into **data science** (turn it into predictions). This repo does
> both, which is why it is a good teacher.

---

## Section 2 — The engine, annotated (`tta_analysis.py`)

Open [../backend/app/services/tta_analysis.py](../backend/app/services/tta_analysis.py)
alongside this. It is ~600 lines but built from a handful of small ideas layered like a
pyramid. **You cannot skip levels** — each rests on the one below.

### 2.0 — Domain constants = encoded hard-won knowledge (lines 31–36)

```python
OVERSPEED_KPH   = 60
GAP_CAP_MIN     = 15.0   # ignore device-offline gaps above this
STOP_MIN_MINUTES = 5.0   # minimum standstill to count as a stop event
HARSH_DELTA_KPH = 25     # |speed jump| between consecutive pings
```

**Lesson:** real pipelines are ~50% these judgment calls. A GPS device dark for 3 h in a
tunnel must *not* count as "3 h stopped" — hence `GAP_CAP_MIN`. Every magic number is a bug
someone hit in production. When you build your own pipeline, **name your constants and
comment *why*.**

### 2.1 — Loading & the first derived field: `gap_min` (lines 46–84)

`_load_bundle` pulls the trip row, its metrics, and the ordered GPS pings, then computes the
**gap between consecutive pings**:

```python
gap_min = 0.0
if prev_ts is not None:
    gap_min = min((ts - prev_ts).total_seconds() / 60.0, GAP_CAP_MIN)
```

This one field unlocks *everything downstream*. Time-series data rarely arrives at fixed
intervals; you almost always have to reconstruct "how long did this ping represent?"
yourself. **This is called "gap attribution."**

### 2.2 — The temporal join, in 4 lines (lines 101–104)

```python
def _slice(pings, start, end):
    """Pings within [start, end) — open-ended when a bound is missing."""
    return [p for p in pings
            if (start is None or p["ts"] >= start) and (end is None or p["ts"] < end)]
```

⭐ **This is the heart of the whole project.** Give it a window → get the pings inside it.
The trip lifecycle is split into **4 business windows** (lines 18–23):

| Window | Business meaning | Question it answers |
|--------|-----------------|---------------------|
| booking → start | pre-dispatch, at plant | *How long did loading take?* |
| start → ata | transit / line-haul | *Was the driver fast/safe?* |
| ata → ata_out | at destination | *How long was detention/unloading?* |
| ata_out → end | release → closure | *Paperwork lag?* |

**One raw GPS stream, re-sliced four ways = four different insights.** That is the
insight-multiplier you noticed, made concrete.

### 2.3 — Movement accounting (lines 107–127)

`_gps_stats` splits `gap_min` by the `moving` flag:

```python
moving_min  = sum(p["gap_min"] for p in sub if p["moving"])
stopped_min = sum(p["gap_min"] for p in sub if not p["moving"])
utilization_pct = 100 * moving_min / (moving_min + stopped_min)
```

Distance uses the *cumulative* odometer, not per-ping deltas — `max(cdist) - min(cdist)` —
which is robust to missing pings. **Lesson:** prefer cumulative/monotonic fields over
summing deltas when the stream is lossy.

### 2.4 — Stream → events: run-length stop detection (lines 130–160)

```python
for p in pings:
    if not p["moving"]:
        block.append(p)        # extend the current stopped run
    else:
        if block: stops.append(block)   # a run just ended
        block = []
```

Consecutive stopped pings collapse into one **stop *event*** (kept only if ≥ 5 min). This
technique — **run-length encoding** — turns a noisy point-stream into a handful of
meaningful spans. Same idea finds "sessions" in web logs or "idle periods" in IoT.

### 2.5 — Events → *business* insight: stop classification (lines 163–180+)

```python
if ata and t >= ata and (ata_out is None or t < ata_out):
    return "Unloading / Detention", "inside ATA → ATA-out window at destination"
if dept and t < dept:
    return "Loading / At plant", "inside booking → dispatch window at origin"
# else fall back to a time-of-day taxonomy (night rest, long halt, …)
```

⭐ **This is the exact moment raw data becomes a management insight.** A stop is just
`(lat, lon, duration)` until you cross-reference *when* it happened against the trip's
windows. Then it becomes "detention at the customer's dock" — something a fleet manager can
act on and bill for.

### 2.6 — The pyramid, summarized

```
        Journey cost model        ← ₹ fuel + driver + idle waste
        Driver 0–100 score        ← harsh events, night%, overspeed%
        Classified stops          ← "Loading" / "Detention" / "Night rest"
        Stop events               ← run-length encoding
        moving/stopped minutes     ← split gap_min by the moving flag
        gap_min per ping          ← the first derived field
        raw GPS pings             ← (ts, lat, lon, speed)
```

Two flat tables at the bottom → a full analytics suite at the top. **Nothing here is
advanced math** — it is disciplined layering of simple transforms. That is 80% of the job.

---

## Section 3 — From engineering to science: correlation & ML

Open [../ml_service/app/features/feature_engineering.py](../ml_service/app/features/feature_engineering.py).

### 3.1 — Feature engineering is the real work

`build_feature_vector` (lines 135–165) assembles ~21 signals into one row a model can learn
from — temporal (`hour`, `is_weekend`), route history, driver history, vehicle stats, and
time-of-day patterns. Study **why each feature exists**, not the algorithm:

- **Temporal features** (lines 11–37): a raw timestamp is useless to a model; `hour`,
  `day_of_week`, `is_weekend`, `time_bucket` expose the *cyclical* structure of traffic.
- **History features** (lines 40–111): `route_avg_duration`, `driver_eta_success`,
  `vehicle_avg_speed` — these come from the **summary tables** (Section 4), which is why
  pre-aggregation matters: the model reads one indexed row instead of scanning millions.
- **Categorical encoding** (lines 155–158): `time_bucket` → integer, because models need
  numbers.
- **Null handling** (line 163): `df.fillna(0)` — every real dataset has holes.

> **Golden rule:** *feature engineering ≫ algorithm choice.* A mediocre model on great
> features beats a fancy model on raw columns. 80% of "data science" is the code in this
> one file.

### 3.2 — Where the correlations come from

The "correlation between data" you observed is the **model discovering statistical
relationships across features** — e.g. *"2 pm departures, on this route, by a low-compliance
driver → +40 min late."* No human wrote that rule; XGBoost inferred it from the feature
matrix. Two distinctions to internalize (see the README's 6-model table):

| | **Supervised** | **Unsupervised** |
|--|----------------|------------------|
| Has a "right answer" (label)? | Yes | No |
| Example here | ETA Predictor (you know actual duration) | Anomaly Detector (Isolation Forest — just finds "weird" trips) |
| Learns | feature → target mapping | structure / outliers |

### 3.3 — Correlation ≠ causation (the trap)

The Driver Scorer weights ETA-compliance at 40%. But a driver on the Mumbai–Delhi corridor
faces more traffic than one on rural routes — is a low score the *driver's* fault or the
*route's*? This is **confounding**. Good data science always asks "what else could explain
this?" The hands-on notebook has an exercise on exactly this.

---

## Section 4 — The foundation: SQL & dimensional modeling

This is the least glamorous and **most important** part. Open
[../migrations/schema.sql](../migrations/schema.sql) and do `sql_exercises.sql` in this
folder.

### 4.1 — Star schema (Kimball dimensional modeling)

The ETL dedups 7.4 M trip rows into small **dimension** tables + one big **fact** table:

```
        dimensions (the nouns, deduplicated)
   drivers   vehicles   locations   customers
      \         |          |          /
       \        |          |         /
        \       |          |        /
          ▶  trips (fact — 7.4M rows, links via IDs) ◀
```

- **Fact table** (`trips`, `tta_trips`): one row per *event*, big, append-only, links out
  via IDs, holds the *measures* (duration, distance, delay).
- **Dimension tables** (`drivers`, `locations`): the *descriptive nouns*, deduplicated,
  small, hold the *attributes* (name, phone, coordinates).

**Why?** Storing `"Ramesh Kumar"` on 7.4 M rows wastes space and makes "rename a driver" a
7.4 M-row update. Store it once, reference `driver_id`. This is normalization for analytics.

### 4.2 — Summary tables = the compute/storage trade-off

`driver_summary`, `route_summary`, `route_time_patterns` are **pre-aggregated** (ETL PASS 3).
You spend storage + write-time so that reads are instant:

- Dashboard KPI → one indexed lookup, not a full-table scan.
- ML feature fetch → `get_route_features` reads one row
  ([feature_engineering.py:40-59](../ml_service/app/features/feature_engineering.py#L40-L59)).

This "**compute once, read many**" idea is why the dashboard feels fast, and it is exactly
what tools like **dbt** and **Airflow** orchestrate at scale. (Astronomer/Airflow skills are
available in this workspace if you later want to see PASS 1/2/3 become scheduled DAGs.)

### 4.3 — Multi-tenancy (a real production concern)

See [../backend/app/core/consignor.py](../backend/app/core/consignor.py): facts filter on
`cnr_id`, summaries carry a `cnr_id` dimension (rollup row = 0). This is how one database
serves many customers without leaking data between them — a topic most tutorials skip but
every real system needs.

---

## Section 5 — Beyond the basics (where to go next)

Once Sections 2–4 click, these files extend the same ideas:

| Want to learn… | Open | Technique |
|----------------|------|-----------|
| **Graph / network analysis** | `services/tta_network.py` | routes as a weighted graph, hub detection, Dijkstra |
| **Lookup tables vs. API calls** | `services/tta_geo.py` | offline geocoding — trade coverage for zero latency/cost |
| **Cohort/segment analysis** | `services/tta_plant_delay.py` | grouping + comparing subgroups |
| **Observability** | `logs/etl_events_*.jsonl` | structured event logs — every ingest run is auditable |
| **Orchestration** | `services/tta_api_sync.py` | scheduled polling, windowed incremental loads |

---

## Suggested learning order (do them in this order)

1. **SQL + star schema** — `sql_exercises.sql` + skim `schema.sql`. Foundation for all else.
2. **The temporal join** — reimplement `_slice` yourself in the notebook.
3. **Deriving signals from a stream** — gap attribution + stop detection, from scratch.
4. **Feature engineering** — read `build_feature_vector`; justify each of the 21 features.
5. **Modeling** — the README's 6-model breakdown; supervised vs. unsupervised.
6. **Orchestration** (advanced) — how ingestion runs on a schedule; the ETL logs.

> Start with the notebook (`01_hands_on_trip_analysis.ipynb`) — it makes Sections 2 & 3
> physical: you will load one real trip, slice its GPS, detect stops, and compute a
> correlation with your own hands.

---

## Glossary (terms worth knowing)

- **ETL / ELT** — Extract, Transform, Load. The pipeline that moves raw data → usable tables.
- **Fact / Dimension** — event table (measures) vs. descriptive lookup (attributes).
- **Star schema** — one fact table surrounded by dimensions. The default analytics layout.
- **Temporal / as-of join** — matching a time-series against event windows.
- **Gap attribution** — assigning a duration to each irregular time-series sample.
- **Run-length encoding** — collapsing consecutive equal values into spans/events.
- **Feature engineering** — turning raw columns into model-ready numeric signals.
- **Supervised / Unsupervised** — learning with labels vs. finding structure without them.
- **Confounding** — a hidden variable that explains an apparent correlation.
- **Materialization / pre-aggregation** — pre-computing summaries to make reads fast.
