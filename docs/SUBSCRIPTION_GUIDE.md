# Smart-Truck ML — Subscription Guide

This service exposes the trained ML models as a subscription API. A client sends
HTTP requests with parameters, the server runs the model, and returns the
result. Access to each model is controlled by the **subscription tier** on the
caller's API key.

For the full request/response shape of every endpoint, see
[API_REFERENCE.md](API_REFERENCE.md).

---

## 1. Tiers

| Tier | Included models | Best for |
|---|---|---|
| **basic** | ETA, Driver Scores, Demand Forecast, Trip Forecast, Registry browse | Dispatchers needing trip-time and demand visibility. |
| **pro** | All of basic + SLA, Anomaly Scan, Fatigue, Route Optimizer, Driver Recommender, Hubs | Ops teams running active risk and routing decisions. |
| **enterprise** | All of pro + Client Demand Forecaster + model training & cache admin | Customers training private models, multi-tenant integrators. |

The exact endpoint → tier mapping lives in [`config/api_keys.py`](../config/api_keys.py)
under `TIER_MODELS` and is the source of truth — edit it there and restart the
service to change what each tier can call.

---

## 2. How a subscriber uses the API

1. Receive a key from support (see §3 for issuance).
2. On every request, send it in the `X-API-Key` header.
3. Hit any endpoint included in your tier.

**Minimal example**

```bash
curl -X POST https://api.smart-truck.example.com/ml/predict/eta \
  -H "X-API-Key: sk_live_8a9d2f...c0" \
  -H "Content-Type: application/json" \
  -d '{"origin":"Mumbai","destination":"Pune"}'
```

**Python**

```python
import requests

API = "https://api.smart-truck.example.com"
KEY = "sk_live_8a9d2f...c0"

r = requests.post(
    f"{API}/ml/predict/eta",
    headers={"X-API-Key": KEY},
    json={"origin": "Mumbai", "destination": "Pune", "driver_id": 1042},
    timeout=15,
)
r.raise_for_status()
print(r.json()["predicted_duration_minutes"])
```

**JavaScript (fetch)**

```js
const res = await fetch(`${API}/ml/predict/eta`, {
  method: "POST",
  headers: { "X-API-Key": KEY, "Content-Type": "application/json" },
  body: JSON.stringify({ origin: "Mumbai", destination: "Pune" }),
});
const data = await res.json();
```

---

## 3. Issuing keys (operator side)

Keys are configured via the `ML_API_KEYS` environment variable as a
comma-separated list of `key:tier:client_name` entries.

```bash
# .env
ML_API_AUTH_ENABLED=1
ML_API_KEYS="sk_live_8a9d2f...c0:pro:acme_logistics,sk_live_1b3c...:basic:beta_corp"
```

* `key` — opaque string. Use 32+ random chars (`openssl rand -hex 24`).
* `tier` — one of `basic`, `pro`, `enterprise`.
* `client_name` — used in logs for attribution. No spaces.

After editing, restart `ml-service`. The middleware logs how many keys were
loaded at startup:

```
config.api_keys - INFO - Loaded 12 API keys (auth_enabled=True)
```

**Local dev:** set `ML_API_AUTH_ENABLED=0` (the default) and auth is bypassed
entirely — every request is treated as an `enterprise` "local_dev" client. Do
**not** ship this to production.

---

## 4. What gets logged

Each request logs one line including the calling client and tier:

```
2026-06-29 20:14:11 [INFO] ml_service.app.main: <<< POST /ml/predict/eta  200  142ms  client=acme_logistics/pro
```

Use this to build per-client usage reports, bill on call counts, or detect
runaway integrations.

---

## 5. Error handling on the client

Treat these as the contract — your client should retry **only** on `5xx`.

| HTTP | Meaning | Recommended action |
|---|---|---|
| `200` | Success | Use the payload. |
| `401` | Missing or invalid key | Stop. Surface to the user, check `X-API-Key` is sent. |
| `403` | Tier doesn't include this endpoint | Stop. Upsell the customer or fall back to an allowed endpoint. |
| `404` | Resource not found / model not trained | Don't retry. Verify your inputs (driver_id, route name). |
| `429` *(future)* | Rate limit | Back off using exponential delay; honour `Retry-After`. |
| `5xx` | Server error | Retry with jitter, up to ~3 times. |

Response body is always JSON of the form `{ "detail": "..." }` for errors.

---

## 6. Rate limits (planned)

The current build does **not** enforce per-key rate limits — every authenticated
request is served. Roadmap:

* Soft cap per tier (e.g. basic 60 req/min, pro 300 req/min, enterprise 1500
  req/min), enforced via a Redis token bucket keyed on `api_client.key`.
* `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `Retry-After` headers on
  every response.

Until then, treat tiers as a soft guide and instrument your own client-side
budget.

---

## 7. Versioning and stability

* The API is currently `v3.1` and stable for the listed endpoints.
* Breaking changes will live under a new prefix (e.g. `/v4/ml/predict/eta`); the
  old prefix continues to serve old clients for at least one quarter.
* Model upgrades (a new `eta_predictor` version) are transparent — the same
  endpoint serves whichever version is `is_active = 1` in the `ml_models`
  registry.

---

## 8. Support & next steps

* **Endpoint reference:** [API_REFERENCE.md](API_REFERENCE.md)
* **Source of truth for tier → endpoint mapping:** [`config/api_keys.py`](../config/api_keys.py)
* **Service entrypoint:** [`ml_service/app/main.py`](../ml_service/app/main.py)
* **Interactive try-it-out:** `GET /docs` (Swagger UI on the running service)
