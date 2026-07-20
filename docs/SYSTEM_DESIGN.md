# Smart-Truck — System Design (explained simply)

*2026-07-16. Written so anyone can explain the architecture in a meeting
without reading code.*

---

## 1. The one-line story

> **Files (later: live feed) come in → we clean and store them in 4 layers →
> analysis engines read the layers → the React dashboard shows reports →
> housekeeping jobs keep the database small and safe.**

---

## 2. The architecture, layer by layer

```mermaid
flowchart LR
    subgraph IN["1 · INGEST"]
        A[TTA export file<br/>upload / API] --> B[Parser & Cleaner<br/>tta_ingestion.py]
    end
    subgraph STORE["2 · STORE (MySQL smart_truck)"]
        B --> C[(Trip Layer<br/>consignors · tta_trips · tta_trip_metrics)]
        B --> D[(GPS Layer<br/>tta_trip_gps — the heavy one)]
        B --> E[(Pattern Layer<br/>tta_waypoints · tta_waypoint_stats<br/>+ legacy summaries)]
        B --> F[(Compat Layer<br/>drivers · vehicles · locations · trips)]
    end
    subgraph ANALYZE["3 · ANALYZE (on request)"]
        C & D --> G[Trip Analysis<br/>tta_analysis.py]
        D --> H[Network Analytics<br/>tta_network.py]
        G --> I[Weather Correlator<br/>tta_weather.py + Open-Meteo]
    end
    subgraph SERVE["4 · SERVE"]
        G & H & I & E --> J[FastAPI /api/v1/tta/*]
        J --> K[React Dashboard<br/>maps · reports · comparison]
    end
    subgraph LIFE["5 · HOUSEKEEPING (nightly)"]
        D -. archive+delete .-> L[Retention Purge]
        C & D & E -. mysqldump .-> M[Auto Backup + rotation]
    end
```

### Layer 1 — Ingest (the front door)
One service ([tta_ingestion.py](../backend/app/services/tta_ingestion.py))
accepts the TTA export (file upload or server path), understands both the
sectioned text format and pure JSON, normalises every date/duration/NA value,
and writes everything in one transaction. **Re-uploading the same file is
always safe** — every table has a natural key, duplicates are skipped.
When the live pipeline arrives, only this layer changes; everything
downstream stays as-is.

### Layer 2 — Store (four kinds of tables, four jobs)

| Layer | Tables | Size | Job |
|---|---|---|---|
| **Trip layer** | consignors, tta_trips, tta_trip_metrics | small, keep forever | the business record (who/what/when + provider metrics + raw_json so nothing is ever lost) |
| **GPS layer** | tta_trip_gps | **heavy** (~1,000 rows/trip → ~3M/day at full volume) | raw pings; the only table that needs lifecycle management |
| **Pattern layer** | tta_waypoints, tta_waypoint_stats, weather cache, legacy summaries | small | **pre-digested knowledge**: every waypoint ever seen + its behaviour profile, cached weather, driver/route summaries — cheap to query forever, reusable by route/driver/ETA analysis |
| **Compat layer** | drivers, vehicles, locations, trips | small | keeps every pre-existing page (Dashboard, Drivers, Routes…) working untouched |

Key design idea: **raw data is heavy and disposable; patterns are light and
permanent.** GPS pings age out after 180 days, but the waypoint patterns
distilled from them stay forever.

### Layer 3 — Analyze (compute on request, store only patterns)
Per-trip analysis (lifecycle windows booking→dispatch→ATA→ATA-out→closing,
stops, speed, driving score, waypoints, cost) is computed **on request** from
stored pings — no stale precomputed reports. Fleet-wide queries use MySQL
window functions. Weather is fetched **on demand** from Open-Meteo at the
trip's own path and cached on a 25-km grid so repeats are free.

### Layer 4 — Serve
FastAPI (port 8000) exposes everything under `/api/v1/tta/*`; the React app
(Vite, port 5173) renders it — Leaflet dark maps with hot zones, Recharts
reports, comparison, registry drill-downs.

### Layer 5 — Housekeeping (how we survive 3,000 trips/day)
- **Volume math**: 3,000 trips × ~1,000 pings = **~3M rows/day, ~90M/month** —
  only in `tta_trip_gps`; everything else grows slowly.
- **Retention purge**: pings of trips ended > `GPS_RETENTION_DAYS` (180) are
  first archived to `backups/archive/*.jsonl.gz`, then deleted in 20k-row
  batches (no long locks). Trips/metrics/patterns are never deleted.
- **Auto backup**: nightly `mysqldump → .sql.gz`, newest 14 kept.
- **One command for both** (Windows Task Scheduler):
  `python -m backend.app.services.db_maintenance daily`
- **Growth path** (when, not if):
  1. now → indexes + gap-capped window queries (done);
  2. ~50M+ rows → nightly **pre-aggregated summaries** feed the Network page
     (service layer already isolates the SQL, only the source table changes);
  3. 10× more → MySQL partitioning by month, or the lakehouse — the ping key
     (trip, device, timestamp) already fits that world.

---

## 3. Why it's built this way (the 6 decisions to quote in a meeting)

1. **Idempotent ingest** — any file can be re-uploaded any time; nothing double-counts.
2. **Raw + parsed, always** — every provider value is stored raw (audit) *and*
   parsed (analysis), plus full `raw_json`; new feed columns can never be lost.
3. **Hot/cold data split** — heavy GPS ages out on a timer; light business
   records and distilled patterns live forever.
4. **Patterns are stored, reports are computed** — waypoint behaviour is
   written to tables (reusable by any future analysis); trip reports are
   computed fresh per request (never stale).
5. **External data on demand + cached** — weather costs 0 API calls the second time.
6. **Nothing old broke** — legacy tables/pages still work; the TTA world is
   additive, not a rewrite.

---

## 4. Where each thing lives (quick index)

| What | File |
|---|---|
| Schema (TTA tables) | `migrations/schema_tta.sql` |
| Ingest / preprocessing | `backend/app/services/tta_ingestion.py` |
| Per-trip analysis engine | `backend/app/services/tta_analysis.py` |
| Weather correlator | `backend/app/services/tta_weather.py` |
| Waypoint registry (pattern store) | `backend/app/services/tta_waypoints.py` |
| Fleet network analytics | `backend/app/services/tta_network.py` |
| Backup / purge / status | `backend/app/services/db_maintenance.py` |
| All endpoints | `backend/app/api/tta.py` (prefix `/api/v1/tta`) |
| Pages | `frontend/src/pages/TTA*.tsx` (list, detail, analysis, waypoints, network, compare) |
| DB reset | `scripts/reset_database.py` |
| Feature/data roadmap | `docs/NEXTGEN_FEATURES.md` |
