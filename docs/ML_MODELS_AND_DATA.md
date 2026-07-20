# Smart-Truck — ML Models, Data & Prediction Factors

> A single reference for **what data we hold**, **what models we run**, and **exactly which factors each model combines** to make its prediction. Grounded in the live codebase (`ml_service/app/models/`).

---

## 1. Overview

The platform runs **9 trained, live models** plus **2 designed-but-not-yet-trained** models. Every model is built **only from the trip data we already collect** — no external data purchase required.

| # | Model | Type | Predicts / Produces | Status |
|---|-------|------|---------------------|--------|
| 1 | ETA Predictor | Regression | Trip duration (minutes) → arrival time | ✅ Live |
| 2 | Anomaly Detector | Unsupervised | Flags abnormal trips | ✅ Live |
| 3 | Driver Scorer | Weighted scoring | Driver reliability score 0–100 | ✅ Live |
| 4 | Demand Forecaster | Forecasting | Trips per route, next 7 days | ✅ Live |
| 5 | Route Optimizer | Graph + Regression | Fastest path + hub analysis | ✅ Live |
| 6 | Driver Recommender | Ranking | Best drivers for a route | ✅ Live |
| 7 | SLA Predictor | Classification | On-time probability + reasons | ✅ Live |
| 8 | Fatigue Predictor | Classification | Driver fatigue risk | ✅ Live |
| 9 | Client Demand Forecaster | Forecasting | Trips per customer, next 7 days | ✅ Live |
| 10 | Fuel Predictor | Regression | Estimated fuel/cost | ⚪ Designed, not trained |
| 11 | LSTM Sequence Predictor | Deep learning | Next-trip duration from driver history | ⚪ Designed, not trained |

---

## 2. What Data We Have

### 2.1 Raw source
- **Main CSV**: `data-analysis/data/tbl_trip_data20260128.csv` — ~7.4M trip rows.
- **Waypoint files**: `journey-insights/Datasets/Waypoint_*.xls` (GPS traces).

Raw trip columns (36): `i_trip_no, i_cnr_id, s_cnr_name, s_asset_id, s_device_id, c_trip_type, i_org_node_no, s_org_node_name, i_dest_node_no, s_dest_node_name, dt_booking, dt_trip_start, i_trans_id, s_trans_name, s_cne_name, c_trip_status, s_close_reason, dt_trip_eta, dt_trip_ata, s_invoice, dt_trip_end, s_created_by, dt_created, s_modified_by, dt_modified, s_card_id, s_shipment_id, s_event_code, s_driver_name, s_driver_mobile_no, s_gate_entry_no, s_asset_type, s_trip_type_desc, s_final_dest, i_route_id`.

### 2.2 Database (MySQL `smart_truck`)

**Fact table — `trips`** (one row per trip). Key fields the models use:
- Identity/links: `driver_id, vehicle_id, origin_id, destination_id, customer_id`
- Timestamps: `trip_start, trip_end, trip_eta, ata_in, ata_out, dt_created, dt_updated`
- Distances: `trip_km, total_dist, cover_dist`
- Pre-computed analytics: `trip_duration_minutes, eta_met, eta_delay_minutes, avg_speed_kmph`
- Quality flag: `eta_data_status` (`available` = usable for ML)
- Business: `trip_status, material_desc, invoice_no`, device info

**Dimension tables**: `drivers`, `vehicles`, `locations`, `customers`.

### 2.3 Summary tables (the "feature store")
These are refreshed by `scripts/refresh_summaries.py` and are what most models actually read at prediction time:

| Table | Grain | Holds |
|-------|-------|-------|
| `driver_summary` | per driver | avg duration, avg speed, ETA success rate, total trips, vehicles used, total distance |
| `route_summary` | per origin→destination | avg duration, avg distance, avg speed, trip count, ETA success rate |
| `vehicle_summary` | per vehicle | avg speed, total trips, ETA success rate |
| `route_time_patterns` | route × hour × day | avg duration, trip count, ETA success by time slot |
| `daily_fleet_stats` | per day | fleet-wide rollups |

### 2.4 Key derived signals (deltas between timestamps)
| Signal | Formula |
|--------|---------|
| Booking lead time | `trip_start − dt_booking` |
| Promised transit | `trip_eta − trip_start` |
| Actual transit | `ata_in − trip_start` |
| ETA delay | `ata_in − trip_eta` (drives `eta_met`) |
| Closeout / unload | `trip_end − ata_in` |
| Trip duration | `trip_duration_minutes` |

---

## 3. The Models — What Each One Combines to Predict

Each section lists the **target** (what it predicts) and the **exact factors** combined, grouped by source.

---

### Model 1 — ETA Predictor
**File:** `models/eta_predictor.py` · **Predicts:** `trip_duration_minutes` (→ arrival time) · **Algorithm:** XGBoost vs LightGBM (keeps the better one)

**Factors combined (22):**
- **Time:** hour, day_of_week, is_weekend, month, time_bucket (morning/afternoon/evening/night)
- **Route** (`route_summary`): avg duration, avg distance, trip count, ETA success rate
- **Driver** (`driver_summary`): avg duration, avg speed, ETA success rate, total trips, vehicles used
- **Vehicle** (`vehicle_summary`): avg speed, total trips, ETA success rate
- **Route × time** (`route_time_patterns`): avg duration, trip count, ETA success for that slot
- **Trip:** distance (`trip_km`), `is_5am_default` flag (detects placeholder timestamps)

**Output:** predicted minutes + accuracy band (% of predictions within 15/30/60 min). Has an OSRM fallback for brand-new routes with no history.

---

### Model 2 — Anomaly Detector
**File:** `models/anomaly_detector.py` · **Produces:** anomaly flag + score per trip · **Algorithm:** Isolation Forest (unsupervised)

**Factors combined (6):**
- Trip duration (minutes)
- ETA delay (minutes)
- **Duration ratio** = actual duration ÷ route average
- **Delay ratio** = delay ÷ route average duration
- **Hour deviation** = how far the start time is from midnight
- Night-trip flag (10pm–5am)

**Output:** batch scan writes alerts (low/medium/high) with a plain reason, e.g. *"took 3.1× the route average."*

---

### Model 3 — Driver Scorer
**File:** `models/driver_scorer.py` · **Produces:** composite score 0–100 + risk level · **Algorithm:** weighted scoring with Bayesian smoothing

**Factors combined (weighted):**
| Component | Weight | Built from |
|-----------|--------|-----------|
| ETA compliance (Bayesian-smoothed) | 35% | `eta_success_rate`, `total_trips` |
| Speed safety | 15% | `avg_speed_kmph` vs safe band (45–70 km/h) |
| Consistency | 20% | std-dev of trip duration |
| Experience | 20% | `total_trips` (log scale) |
| Efficiency | 10% | distance per trip vs fleet median |
| Safety penalty | − | severe delays, night driving share |

**Key design:** Bayesian smoothing pulls small-sample drivers toward the fleet average, so *4/4 perfect trips cannot outrank a proven veteran*.

---

### Model 4 — Demand Forecaster
**File:** `models/demand_forecaster.py` · **Predicts:** trips per route, next 7 days · **Algorithm:** Ridge regression + exponential smoothing (60/40 ensemble)

**Factors combined:**
- Historical daily trip counts per route (top 50 routes + fleet-wide)
- Day index (trend), day_of_week, month, weekend flag
- 7-day and 14-day moving averages

**Output:** per-route next-7-day forecast + up/down trend label.

---

### Model 5 — Route Optimizer
**File:** `models/route_optimizer.py` · **Produces:** fastest path + alternatives + hubs · **Algorithm:** weighted graph (Dijkstra) + GradientBoosting time predictor

**Factors combined:**
- **Graph:** every origin→destination edge weighted by average duration
- **Time predictor:** hour, day_of_week, is_weekend, month, route avg duration, route trip count, driver avg speed, driver ETA success, vehicle avg speed
- **Hub analysis:** inbound/outbound trip volume per location

**Output:** recommended route, up to 3 alternatives, time-of-day estimate, hub ranking.

---

### Model 6 — Driver Recommender
**File:** `models/driver_recommender.py` · **Produces:** ranked best drivers for a route · **Algorithm:** ranking/scoring, route-experience-first

**Factors combined (per driver × route):**
- Route experience (trips on this exact lane, log scale) — 25%
- ETA compliance on route (Bayesian-smoothed) — 30%
- Speed efficiency (optimal 35–55 km/h) — 15%
- Consistency on route (duration std-dev) — 10%
- Overall experience (total trips) — 20%

**Output:** two ranked lists — drivers with **exact** route experience, then drivers with **similar** (same origin or destination) experience. Never recommends an irrelevant high-scorer.

---

### Model 7 — SLA Predictor
**File:** `models/sla_predictor.py` · **Predicts:** `eta_met` (on-time probability) · **Algorithm:** XGBoost classifier

**Factors combined (20):**
- **Time:** hour, day_of_week, is_weekend, month
- **Route:** avg duration, trip count, ETA success rate, avg distance
- **Driver:** avg duration, avg speed, ETA success rate, total trips
- **Vehicle:** avg speed, total trips, ETA success rate
- **Route × time pattern:** avg duration, trip count, ETA success
- **Trip:** distance (`trip_km`)
- **Driver-on-this-route** *(strongest signal):* trips on this exact route, ETA success on this route

**Output:** on-time probability (0–1) → risk band (low/medium/high/critical) + rule-based contributing factors. Reports accuracy, precision, recall, F1, AUC-ROC.

---

### Model 8 — Fatigue Predictor
**File:** `models/fatigue_predictor.py` · **Predicts:** driver fatigue risk · **Algorithm:** GradientBoosting classifier (heuristic-labelled) with scoring fallback

**Factors combined (14):**
- Trips in last 24h and 7d
- Hours driving in last 24h and 7d
- Recent avg & max trip duration
- Recent avg speed + speed variance
- Night trips in last 7d
- Recent ETA-delay rate + avg delay
- Hours since last trip
- Is current time night?
- Consecutive active days

**Output:** fatigue score → risk level (low/medium/high/critical) + factor list; writes fatigue alerts.

---

### Model 9 — Client Demand Forecaster
**File:** `models/client_demand_forecaster.py` · **Predicts:** trips per customer, next 7 days · **Algorithm:** Ridge + exponential smoothing (reads CSV directly for full client mapping)

**Factors combined:**
- Historical daily trip counts per client (top 100 by volume)
- Day index, day_of_week, month, weekend flag
- 7-, 14- and 30-day moving averages

**Output:** per-client 7-day forecast, growth % (growing/declining/stable) + client profile (top routes, day-of-week pattern, monthly trend).

---

### Models 10 & 11 — Designed, Not Yet Trained
- **Fuel Predictor** (`models/fuel_predictor.py`) — GradientBoosting + RandomForest for fuel litres, efficiency (km/l), cost. Needs fuel/load data before it is reliable. *Not registered in the training pipeline.*
- **LSTM Sequence Predictor** (`models/lstm_predictor.py`) — PyTorch LSTM predicting a driver's next-trip duration from their recent trip sequence. *Not registered, not served.*

---

## 4. Factor → Model Map (which raw inputs feed what)

| Raw input | Feeds |
|-----------|-------|
| `trip_start` (time) | ETA, SLA, Route Optimizer, Fatigue, Demand, Anomaly |
| Origin/Destination (`route`) | ETA, SLA, Route Optimizer, Recommender, Demand |
| `driver_id` history | ETA, SLA, Driver Scorer, Recommender, Fatigue |
| `vehicle_id` history | ETA, SLA, Route Optimizer |
| `trip_km` / distance | ETA, SLA, Anomaly, (Fuel) |
| `eta_met` / delay | SLA (target), Anomaly, Driver Scorer, Fatigue |
| `trip_duration_minutes` | ETA (target), Anomaly, Scorer, Fatigue, (LSTM) |
| Customer (`s_cnr_name`) | Client Demand Forecaster |

---

## 5. How It All Fits Together

```
Raw trips (CSV / MySQL)
        │
        ▼
Summary tables  ──►  driver_summary · route_summary · vehicle_summary · route_time_patterns
        │
        ▼
Feature engineering (ml_service/app/features/feature_engineering.py)
        │
        ├─► ETA Predictor ──────────► "arrives ~11:20am"
        ├─► SLA Predictor ──────────► "72% on-time, reason: new driver on route"
        ├─► Anomaly Detector ───────► alerts on abnormal trips
        ├─► Driver Scorer ──────────► 0–100 driver ranking
        ├─► Driver Recommender ─────► best drivers for a route
        ├─► Route Optimizer ────────► fastest path + hubs
        ├─► Demand Forecaster ──────► trips/route next week
        ├─► Client Demand Forecaster► trips/customer next week
        └─► Fatigue Predictor ──────► overworked-driver warnings
```

**Serving:** all models load via `ml_service/app/serving/model_server.py` (FastAPI, port 8001), cached in memory, registered/versioned in the `ml_models` table.
