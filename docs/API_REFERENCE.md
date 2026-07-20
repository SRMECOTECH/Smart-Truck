# Smart-Truck ML Subscription API — Reference

**Base URL:** `http://<host>:8001`
**Auth:** every protected endpoint requires the header `X-API-Key: <your-key>`.
**Content-Type:** `application/json` for POST bodies.
**Interactive docs:** `GET /docs` (Swagger UI), `GET /openapi.json` (raw schema).

All examples use `curl`. Replace `YOUR_KEY` with your subscription key.

---

## Conventions

| Field | Meaning |
|---|---|
| **Tier** | Minimum subscription tier required: `basic`, `pro`, or `enterprise`. |
| **Cost** | Indicative; one API call = one prediction unless noted. |
| **Idempotent** | Safe to retry — same input → same output. |

**Common error codes**

| Code | Meaning |
|---|---|
| `200` | OK |
| `401` | Missing or invalid `X-API-Key` |
| `403` | Valid key, but your tier does not include this endpoint |
| `404` | Resource not found (e.g. driver_id, client name) or model not loaded |
| `500` | Internal model/server error |

---

## Endpoint index

| # | Method | Path | Model | Tier |
|---|---|---|---|---|
| 1 | GET  | `/health` | — | public |
| 2 | GET  | `/ml` | — | public |
| 3 | POST | `/ml/predict/eta` | ETA Predictor | basic |
| 4 | POST | `/ml/predict/sla` | SLA Predictor | pro |
| 5 | POST | `/ml/scan/anomalies` | Anomaly Detector | pro |
| 6 | GET  | `/ml/drivers/scores` | Driver Scorer | basic |
| 7 | GET  | `/ml/drivers/{driver_id}/score` | Driver Scorer | basic |
| 8 | GET  | `/ml/drivers/fatigue` | Fatigue Predictor | pro |
| 9 | GET  | `/ml/drivers/{driver_id}/fatigue` | Fatigue Predictor | pro |
| 10 | GET  | `/ml/forecast/demand` | Demand Forecaster | basic |
| 11 | GET  | `/ml/forecast/trips` | Demand Forecaster (fleet) | basic |
| 12 | POST | `/ml/optimize/route` | Route Optimizer | pro |
| 13 | GET  | `/ml/optimize/hubs` | Route Optimizer | pro |
| 14 | POST | `/ml/recommend/drivers` | Driver Recommender | pro |
| 15 | GET  | `/ml/clients` | Client Demand Forecaster | enterprise |
| 16 | GET  | `/ml/clients/forecast` | Client Demand Forecaster | enterprise |
| 17 | GET  | `/ml/clients/{client_name}/profile` | Client Demand Forecaster | enterprise |
| 18 | GET  | `/ml/models` | Registry | basic |
| 19 | GET  | `/ml/models/comparison` | Registry | basic |
| 20 | GET  | `/ml/models/{model_name}` | Registry | basic |
| 21 | POST | `/ml/train/{model_name}` | Training (async) | enterprise |
| 22 | POST | `/ml/train/{model_name}/sync` | Training (sync) | enterprise |
| 23 | POST | `/ml/train-all` | Training | enterprise |
| 24 | POST | `/ml/train-tier/{tier}` | Training | enterprise |
| 25 | GET  | `/ml/training/readiness` | Training | enterprise |
| 26 | POST | `/ml/cache/clear` | Admin | enterprise |

---

## 1. Health & info

### `GET /health`
Liveness probe. No auth.

```bash
curl http://localhost:8001/health
```
```json
{ "status": "ok", "service": "smart-truck-ml", "version": "3.0.0", "timestamp": "2026-06-29T20:04:59" }
```

### `GET /ml`
Lists models, tiers, and endpoint groups. No auth.

---

## 2. ETA Predictor — `POST /ml/predict/eta`  *(tier: basic)*

Predicts trip duration in minutes for a given origin / destination, optionally personalised to driver and vehicle. Uses a gradient-boosted regressor over route history, temporal features, driver history, vehicle history, and hour-of-day patterns. Falls back to OSRM for unseen routes.

**Request body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `origin` | string | yes | Location name as stored in `locations.name`. |
| `destination` | string | yes | Same as above. |
| `driver_id` | int | no | If known, sharpens prediction with driver-specific stats. |
| `vehicle_id` | int | no | Same, for vehicle. |
| `trip_km` | float | no | Override route's average distance. |
| `trip_start` | ISO datetime | no | Defaults to "now". Affects hour-of-day pattern. |

**Example**

```bash
curl -X POST http://localhost:8001/ml/predict/eta \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
        "origin": "Mumbai",
        "destination": "Pune",
        "driver_id": 1042,
        "vehicle_id": 311,
        "trip_start": "2026-07-01T07:30:00"
      }'
```

**Response**

```json
{
  "predicted_duration_minutes": 218.4,
  "features_used": { "...": 0.0 },
  "route_avg_duration": 224.1,
  "driver_avg_duration": 209.6
}
```

If OSRM fallback was used you also get `"estimation_source": "osrm_estimate" | "osrm_fallback"` and `"osrm_distance_km"`.

---

## 3. SLA Predictor — `POST /ml/predict/sla`  *(tier: pro)*

Probability a planned trip will land within its committed ETA window, plus a risk bucket and the contributing factors.

**Request body** — same shape as `/ml/predict/eta`.

```bash
curl -X POST http://localhost:8001/ml/predict/sla \
  -H "X-API-Key: YOUR_KEY" -H "Content-Type: application/json" \
  -d '{"origin": "Delhi", "destination": "Jaipur", "driver_id": 502}'
```

**Response (illustrative)**

```json
{
  "on_time_probability": 0.74,
  "prediction": "on_time",
  "risk_level": "medium",
  "contributing_factors": [
    {"factor": "driver_eta_success", "impact": "+0.12"},
    {"factor": "hour_of_day", "impact": "-0.05"}
  ]
}
```

`404` if the SLA model isn't trained yet — train it via `POST /ml/train/sla_predictor`.

---

## 4. Anomaly Detector — `POST /ml/scan/anomalies`  *(tier: pro)*

One-click batch scan: scores all trips in the last `N` days with an Isolation Forest, writes findings to the `alerts` table, returns a summary. No per-trip input required.

**Query params**

| Param | Type | Default | Notes |
|---|---|---|---|
| `days` | int | `7` | 1–90. Window of trips to scan. |

```bash
curl -X POST "http://localhost:8001/ml/scan/anomalies?days=14" \
  -H "X-API-Key: YOUR_KEY"
```

**Response (illustrative)**

```json
{
  "scanned": 4216,
  "flagged": 87,
  "alerts_created": 87,
  "top_anomalies": [
    {"trip_id": 99231, "score": -0.51, "reason": "duration 3.4× route average"}
  ]
}
```

---

## 5. Driver Scorer

### `GET /ml/drivers/scores`  *(tier: basic)*
Top-N drivers ranked by composite score (punctuality, distance covered, anomaly rate, ETA success).

| Query param | Type | Default | Notes |
|---|---|---|---|
| `limit` | int | `100` | 1–1000 |

```bash
curl "http://localhost:8001/ml/drivers/scores?limit=20" \
  -H "X-API-Key: YOUR_KEY"
```

```json
{
  "count": 20,
  "drivers": [
    {
      "driver_id": 1042,
      "driver_name": "Rakesh K.",
      "composite_score": 0.93,
      "risk_level": "low",
      "scores": { "eta_success": 0.95, "anomaly_rate": 0.01 }
    }
  ]
}
```

### `GET /ml/drivers/{driver_id}/score`  *(tier: basic)*
Latest score for a single driver. `404` if no score yet.

---

## 6. Fatigue Predictor

### `GET /ml/drivers/fatigue`  *(tier: pro)*
Fleet-wide fatigue overview: counts by risk bucket and the top at-risk drivers.

### `GET /ml/drivers/{driver_id}/fatigue`  *(tier: pro)*
Per-driver fatigue assessment: consecutive driving days, night-trip ratio, weekly distance, current risk level.

```bash
curl http://localhost:8001/ml/drivers/1042/fatigue \
  -H "X-API-Key: YOUR_KEY"
```

---

## 7. Demand & Trip Forecast

### `GET /ml/forecast/demand`  *(tier: basic)*
Per-route demand for the next 7 days.

| Query param | Type | Notes |
|---|---|---|
| `route` | string | Optional, format `"Origin -> Destination"`. Omit to get all routes. |

### `GET /ml/forecast/trips`  *(tier: basic)*
Fleet-wide trip count forecast (or per-route if `route` is supplied).

```bash
curl "http://localhost:8001/ml/forecast/demand?route=Mumbai%20-%3E%20Pune" \
  -H "X-API-Key: YOUR_KEY"
```

---

## 8. Route Optimizer

### `POST /ml/optimize/route`  *(tier: pro)*
Find the historically-best route between two locations, accounting for hour and day-of-week.

**Request body**

| Field | Type | Required | Notes |
|---|---|---|---|
| `origin` | string | yes | |
| `destination` | string | yes | |
| `trip_km` | float | no | |
| `hour` | int | no | 0–23 |
| `day_of_week` | int | no | 0=Mon … 6=Sun |

```bash
curl -X POST http://localhost:8001/ml/optimize/route \
  -H "X-API-Key: YOUR_KEY" -H "Content-Type: application/json" \
  -d '{"origin": "Bangalore", "destination": "Chennai", "hour": 6, "day_of_week": 1}'
```

### `GET /ml/optimize/hubs`  *(tier: pro)*
Identifies and ranks hub locations by throughput.

---

## 9. Driver Recommender — `POST /ml/recommend/drivers`  *(tier: pro)*

Returns drivers ranked for a specific route. v2 splits the response into drivers with **direct route experience** vs **similar-route** drivers.

**Request body**

| Field | Type | Default | Notes |
|---|---|---|---|
| `origin` | string | — | required |
| `destination` | string | — | required |
| `top_n` | int | `10` | 1–100 |

```bash
curl -X POST http://localhost:8001/ml/recommend/drivers \
  -H "X-API-Key: YOUR_KEY" -H "Content-Type: application/json" \
  -d '{"origin": "Delhi", "destination": "Lucknow", "top_n": 5}'
```

---

## 10. Client Demand Forecaster *(tier: enterprise)*

### `GET /ml/clients`
List all known clients with trip stats.

### `GET /ml/clients/forecast?client=<name>`
7-day demand forecast for one client (partial match) or all clients if `client` omitted.

### `GET /ml/clients/{client_name}/profile`
Top routes, seasonal patterns, and volume stats for a client.

---

## 11. Registry  *(tier: basic)*

| Endpoint | Returns |
|---|---|
| `GET /ml/models` | List of every model version with metrics. |
| `GET /ml/models/comparison` | Side-by-side metrics of the currently-active version of each model. |
| `GET /ml/models/{model_name}` | Detailed metadata for one active model. |

---

## 12. Training & admin  *(tier: enterprise)*

| Endpoint | Notes |
|---|---|
| `POST /ml/train/{model_name}` | Train one model in the background. |
| `POST /ml/train/{model_name}/sync` | Same, blocks until done. |
| `POST /ml/train-all` | Train all 10 models in the background. |
| `POST /ml/train-tier/{tier}` | `daily` / `weekly` / `monthly` scheduled tier. |
| `GET /ml/training/readiness` | Checks whether the DB has enough data to train. |
| `POST /ml/cache/clear?model_name=...` | Drop the in-memory model cache. |

Valid `model_name` values:

```
eta_predictor, sla_predictor, anomaly_detector, driver_scorer,
fatigue_predictor, demand_forecaster, route_optimizer,
driver_recommender, client_demand_forecaster
```

---

## Authentication errors — quick reference

```json
// 401 — no header
{ "detail": "Missing X-API-Key header. Contact support to get a subscription key." }

// 401 — wrong key
{ "detail": "Invalid API key." }

// 403 — tier doesn't include the endpoint
{ "detail": "Your subscription tier 'basic' does not include /ml/predict/sla. Upgrade to access this model." }
```

See [SUBSCRIPTION_GUIDE.md](SUBSCRIPTION_GUIDE.md) for tier pricing, key issuance, and rate-limit policy.
