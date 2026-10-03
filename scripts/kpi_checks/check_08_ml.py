"""ML Insights proof (area 08). Read-only.

The ML service is not running and no model is trained, so the ML endpoints are
exercised IN-PROCESS: ml_service.app.main is mounted in a FastAPI TestClient
(no port, no server) with the API-key dependency stubbed, and the training /
serving query functions are imported and called directly. Nothing here trains,
writes or calls a /train, /cache or /migrate endpoint. The anomaly scan is only
called after asserting that no model file exists (with a model it writes alerts).

The route preview on the ETA / SLA / Recommender / Route Optimizer tabs comes
from the backend (:8090 /locations/route-stats) and is checked over HTTP.
"""
import os
import re
import statistics
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
from config.settings import settings  # noqa: E402
from config.database import get_connection  # noqa: E402

BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
        "AND t.trip_duration_minutes > 0")
LANES = [("JAMSHEDPUR", "CRM BARA"), ("JAMSHEDPUR", "GAMHARIA")]
DRIVERS = [6, 485]

# ---------------------------------------------------------------- config / DB
check("config: settings.DB_NAME resolves to", settings.DB_NAME, "smart_truck")
# load_dotenv never overrides a variable already set in the launching shell, so
# the .env value is what an ML service started from a clean shell will use.
env_db = re.search(r"^DB_NAME=(.*)$", (ROOT / ".env").read_text(encoding="utf-8"), re.M)
check("config: .env DB_NAME", env_db and env_db.group(1).strip(), "smart_truck")
check("config: connection database()", one("SELECT DATABASE()"), "smart_truck")
model_files = sorted(p.name for p in Path(settings.ML_MODELS_DIR).glob("*.joblib"))
check("ml_models dir: model files on disk", len(model_files), 0)
assert not model_files, "a model exists - this script would no longer be read-only (anomaly scan writes alerts)"

# ---------------------------------------------------------------- in-process ML app
from fastapi.testclient import TestClient  # noqa: E402
from ml_service.app.main import app  # noqa: E402
from config.api_keys import authenticate  # noqa: E402

app.dependency_overrides[authenticate] = lambda: None
ml = TestClient(app)
conn = get_connection()

# ---------------------------------------------------------------- ML Hub / Registry
r = ml.get("/ml/models").json()
check("Hub: Models (rows in ml_models)", r["count"], one("SELECT COUNT(*) FROM ml_models"))
check("Hub: Active", sum(1 for m in r["models"] if m["is_active"]),
      one("SELECT COUNT(*) FROM ml_models WHERE is_active = 1"))
check("Registry: comparison (active models)", len(ml.get("/ml/models/comparison").json()),
      one("SELECT COUNT(*) FROM ml_models WHERE is_active = 1"))
check("Driver Scorer: predictions rows", ml.get("/ml/drivers/scores", params={"limit": 200}).json()["count"],
      one("SELECT COUNT(*) FROM predictions p JOIN ml_models m ON m.id = p.model_id "
          "WHERE m.model_name = 'driver_scorer' AND m.is_active = 1 AND p.prediction_type = 'driver_score'"))

rd = ml.get("/ml/training/readiness").json()
for t in ["trips", "drivers", "vehicles", "locations", "route_time_patterns"]:
    check(f"Readiness: {t}", rd[t], one(f"SELECT COUNT(*) FROM {t}"))
# FIXED: summary tables count the cnr_id = 0 rollup (was rollup + per-consignor copies)
for t in ["driver_summary", "route_summary", "vehicle_summary", "daily_fleet_stats"]:
    check(f"Readiness: {t} (rollup rows)", rd[t], one(f"SELECT COUNT(*) FROM {t} WHERE cnr_id = 0"))
check("Readiness: trips_with_duration", rd["trips_with_duration"],
      one("SELECT COUNT(*) FROM trips WHERE trip_duration_minutes > 0"))
# rollup freshness: summary rows vs the raw entities they should cover
check("driver_summary rollup rows = raw drivers with eligible trips", rd["driver_summary"],
      one(f"SELECT COUNT(DISTINCT t.driver_id) FROM trips t JOIN drivers d ON d.id = t.driver_id WHERE {BASE}"))
check("route_summary rollup rows = raw lanes with eligible trips", rd["route_summary"],
      one(f"SELECT COUNT(*) FROM (SELECT lo.name o, ld.name d FROM trips t JOIN locations lo ON lo.id = t.origin_id "
          f"JOIN locations ld ON ld.id = t.destination_id WHERE {BASE} GROUP BY lo.name, ld.name) x"))
check("vehicle_summary rollup rows = raw vehicles with eligible trips", rd["vehicle_summary"],
      one(f"SELECT COUNT(DISTINCT t.vehicle_id) FROM trips t JOIN vehicles v ON v.id = t.vehicle_id WHERE {BASE}"))
check("route_time_patterns: one row per (lane, hour, dow)", one("SELECT COUNT(*) FROM route_time_patterns"),
      one("SELECT COUNT(*) FROM (SELECT DISTINCT origin, destination, hour_of_day, day_of_week FROM route_time_patterns) x"))

# ---------------------------------------------------------------- model endpoints say "not trained"
def status(method, path, **kw):
    resp = getattr(ml, method)(path, **kw)
    body = resp.json()
    msg = body.get("detail") or body.get("error") if isinstance(body, dict) else None
    return resp.status_code, bool(msg and re.search(r"not (loaded|trained|available)", msg, re.I))

lane = {"origin": "JAMSHEDPUR", "destination": "CRM BARA"}
for name, method, path, kw, code in [
    ("SLA predict", "post", "/ml/predict/sla", {"json": lane}, 404),
    ("Fatigue fleet", "get", "/ml/drivers/fatigue", {}, 404),
    ("Recommender", "post", "/ml/recommend/drivers", {"json": lane}, 404),
    ("Trip forecast", "get", "/ml/forecast/trips", {}, 404),
    ("Demand forecast", "get", "/ml/forecast/demand", {}, 200),
    ("Route optimize", "post", "/ml/optimize/route", {"json": lane}, 404),
    ("Hubs", "get", "/ml/optimize/hubs", {}, 200),
    ("Clients", "get", "/ml/clients", {}, 404),
    ("Anomaly scan", "post", "/ml/scan/anomalies", {"params": {"days": 7}}, 200),
]:
    check(f"Not-trained honesty: {name} (HTTP, says not loaded/trained)",
          status(method, path, **kw), (code, True))
eta = ml.post("/ml/predict/eta", json={**lane, "driver_id": 6, "trip_start": "2026-09-30T10:00:00"}).json()
check("ETA predict: predicted_duration_minutes with no model", eta["predicted_duration_minutes"], None)

# ---------------------------------------------------------------- serving features vs raw
from ml_service.app.features import feature_engineering as fe  # noqa: E402

for o, d in LANES:
    f = fe.get_route_features(conn, o, d)
    raw = sql(f"""SELECT COUNT(*) n, AVG(t.trip_duration_minutes) dur, AVG(t.trip_km) km,
                         SUM(t.eta_met = 1) / NULLIF(COUNT(t.eta_met), 0) * 100 eta
                  FROM trips t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id
                  WHERE lo.name = %s AND ld.name = %s AND {BASE}""", (o, d))[0]
    check(f"Feature route_trip_count {o}->{d}", f["route_trip_count"], raw["n"])
    check(f"Feature route_avg_duration {o}->{d}", f["route_avg_duration"], raw["dur"], 0.01)
    check(f"Feature route_avg_distance {o}->{d}", f["route_avg_distance"], raw["km"], 0.01)
    check(f"Feature route_eta_success {o}->{d}", f["route_eta_success"], raw["eta"], 0.01)

for drv in DRIVERS:
    f = fe.get_driver_features(conn, drv)
    raw = sql(f"""SELECT COUNT(*) n, AVG(trip_duration_minutes) dur, AVG(avg_speed_kmph) spd,
                         SUM(eta_met = 1) / NULLIF(COUNT(eta_met), 0) * 100 eta, COUNT(DISTINCT vehicle_id) veh
                  FROM trips t WHERE t.driver_id = %s AND {BASE}""", (drv,))[0]
    check(f"Feature driver_total_trips d{drv}", f["driver_total_trips"], raw["n"])
    check(f"Feature driver_avg_duration d{drv}", f["driver_avg_duration"], raw["dur"], 0.01)
    check(f"Feature driver_avg_speed d{drv}", f["driver_avg_speed"], raw["spd"], 0.01)
    check(f"Feature driver_eta_success d{drv}", f["driver_eta_success"], raw["eta"], 0.01)
    check(f"Feature driver_vehicles_used d{drv}", f["driver_vehicles_used"], raw["veh"])

veh = one(f"SELECT t.vehicle_id FROM trips t WHERE {BASE} GROUP BY t.vehicle_id ORDER BY COUNT(*) DESC LIMIT 1")
f = fe.get_vehicle_features(conn, veh)
raw = sql(f"""SELECT COUNT(*) n, AVG(avg_speed_kmph) spd, SUM(eta_met = 1) / NULLIF(COUNT(eta_met), 0) * 100 eta
              FROM trips t WHERE t.vehicle_id = %s AND {BASE}""", (veh,))[0]
check(f"Feature vehicle_total_trips v{veh}", f["vehicle_total_trips"], raw["n"])
check(f"Feature vehicle_avg_speed v{veh}", f["vehicle_avg_speed"], raw["spd"], 0.01)

tp = fe.get_time_pattern_features(conn, "JAMSHEDPUR", "CRM BARA", 10, 4)  # 10:00, MySQL DAYOFWEEK 4 = Wed
raw = sql("""SELECT COUNT(*) n, AVG(t.trip_duration_minutes) dur FROM trips t
             JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id
             WHERE lo.name = 'JAMSHEDPUR' AND ld.name = 'CRM BARA' AND t.trip_start IS NOT NULL
               AND t.trip_duration_minutes IS NOT NULL AND t.eta_data_status = 'available'
               AND HOUR(t.trip_start) = 10 AND DAYOFWEEK(t.trip_start) = 4""")[0]
check("Feature time_pattern_trip_count CRM BARA Wed 10h", tp["time_pattern_trip_count"], raw["n"] if raw["n"] >= 2 else 0)
check("Feature time_pattern_avg_duration CRM BARA Wed 10h", tp["time_pattern_avg_duration"],
      raw["dur"] if raw["n"] >= 2 else None, 0.01)
check("ETA serving: route_avg_duration echoed", eta["route_avg_duration"],
      fe.get_route_features(conn, "JAMSHEDPUR", "CRM BARA")["route_avg_duration"])

# ---------------------------------------------------------------- training queries: one row per trip / driver
from ml_service.app.models import (eta_predictor, sla_predictor, anomaly_detector, route_optimizer,  # noqa: E402
                                   fuel_predictor, driver_scorer, driver_recommender, fatigue_predictor,
                                   demand_forecaster, client_demand_forecaster)

def raw_count(where):
    return one(f"SELECT COUNT(*) FROM trips t WHERE {where}")

eta_df = eta_predictor.fetch_training_data(conn)
check("Fan-out ETA training rows = eligible trips", len(eta_df),
      raw_count(BASE + " AND t.trip_duration_minutes < 50000 AND t.trip_start IS NOT NULL"))
sla_df = sla_predictor.fetch_sla_training_data(conn)
check("Fan-out SLA training rows", len(sla_df), raw_count(BASE + " AND t.eta_met IS NOT NULL AND t.trip_start IS NOT NULL"))
check("Fan-out SLA distinct trip_id = rows", sla_df["trip_id"].nunique(), len(sla_df))
an_df = anomaly_detector.fetch_anomaly_data(conn)
check("Fan-out Anomaly training rows", len(an_df), raw_count(BASE + " AND t.trip_start IS NOT NULL"))
check("Fan-out Anomaly distinct trip_id = rows", an_df["trip_id"].nunique(), len(an_df))
scan_df = anomaly_detector.fetch_recent_unscanned_trips(conn, days=7)
check("Fan-out Anomaly 7-day scan rows (Trips Scanned)", len(scan_df),
      raw_count(BASE + " AND t.trip_start IS NOT NULL AND t.trip_start >= DATE_SUB(NOW(), INTERVAL 7 DAY) "
                "AND t.id NOT IN (SELECT trip_id FROM alerts WHERE alert_type = 'anomaly' AND trip_id IS NOT NULL)"))
ro_df = route_optimizer.fetch_route_graph_data(conn)
check("Fan-out Route optimizer graph rows", len(ro_df),
      raw_count(BASE + " AND t.trip_duration_minutes < 50000 AND t.trip_start IS NOT NULL"))
hub_df = route_optimizer.fetch_multi_stop_trips(conn)
check("Route optimizer hub input total trips", int(hub_df["trip_count"].sum()),
      one(f"SELECT COUNT(*) FROM trips t JOIN locations lo ON lo.id = t.origin_id "
          f"JOIN locations ld ON ld.id = t.destination_id WHERE {BASE}"))
fu_df = fuel_predictor.fetch_fuel_data(conn)
check("Fan-out Fuel distinct trip_id = rows", fu_df["trip_id"].nunique() if "trip_id" in fu_df else len(fu_df), len(fu_df))
ds_df = driver_scorer.fetch_driver_data(conn)
check("Fan-out Driver scorer: one row per driver", ds_df["driver_id"].nunique(), len(ds_df))
check("Driver scorer population (>=3 eligible trips)", len(ds_df),
      one(f"SELECT COUNT(*) FROM (SELECT t.driver_id FROM trips t JOIN drivers d ON d.id = t.driver_id "
          f"WHERE {BASE} GROUP BY t.driver_id HAVING COUNT(*) >= 3) x"))
rec_df = driver_recommender.fetch_driver_overall_stats(conn)
check("Fan-out Recommender overall stats: one row per driver", rec_df["driver_id"].nunique(), len(rec_df))
fat_df = fatigue_predictor.fetch_driver_activity_data(conn)
check("Fan-out Fatigue activity rows", len(fat_df), raw_count(BASE + " AND t.trip_start IS NOT NULL AND t.driver_id IS NOT NULL"))

# ---------------------------------------------------------------- driver scorer inputs vs raw
ts_df = driver_scorer.fetch_driver_trip_stats(conn).set_index("driver_id")
for drv in DRIVERS:
    row = ds_df[ds_df["driver_id"] == drv].iloc[0]
    trips_ = sql(f"SELECT trip_duration_minutes d, eta_met, eta_delay_minutes dl, trip_km FROM trips t "
                 f"WHERE t.driver_id = %s AND {BASE}", (drv,))
    durs = [float(x["d"]) for x in trips_]
    known = [x["eta_met"] for x in trips_ if x["eta_met"] is not None]
    check(f"Scorer input total_trips d{drv}", row["total_trips"], len(trips_))
    check(f"Scorer input eta_success_rate d{drv}", row["eta_success_rate"],
          round(100 * sum(1 for k in known if k == 1) / len(known), 2) if known else None, 0.01)
    check(f"Scorer input total_distance_km d{drv}", row["total_distance_km"],
          round(sum(float(x["trip_km"] or 0) for x in trips_), 2), 0.05)
    check(f"Scorer input duration_stddev d{drv} (population)", ts_df.loc[drv, "duration_stddev"],
          round(statistics.pstdev(durs), 2), 0.01)
    check(f"Scorer input severe_delays (>120 min) d{drv}", ts_df.loc[drv, "severe_delays"],
          sum(1 for x in trips_ if x["dl"] is not None and float(x["dl"]) > 120))

# ---------------------------------------------------------------- fatigue inputs vs raw
# same dtype preparation train() does before building features
for c in ["trip_duration_minutes", "avg_speed_kmph", "eta_delay_minutes"]:
    fat_df[c] = fat_df[c].astype(float)
fat_df["avg_speed_kmph"] = fat_df["avg_speed_kmph"].fillna(0)
fat_df["eta_met"] = fat_df["eta_met"].astype(float)
for c in ["trip_start", "trip_end"]:
    fat_df[c] = fat_df[c].astype("datetime64[ns]")
feats = {f["driver_id"]: f for f in fatigue_predictor.build_fatigue_features(fat_df)}
for drv in DRIVERS:
    trips_ = sql(f"SELECT trip_start s, trip_duration_minutes d FROM trips t WHERE t.driver_id = %s "
                 f"AND {BASE} AND t.trip_start IS NOT NULL ORDER BY trip_start DESC", (drv,))
    ref = trips_[0]["s"]
    w24 = [x for x in trips_ if x["s"] >= ref - timedelta(hours=24)]
    w7 = [x for x in trips_ if x["s"] >= ref - timedelta(days=7)]
    days = sorted({x["s"].date() for x in trips_}, reverse=True)
    streak = 1
    for a, b in zip(days, days[1:]):
        if (a - b).days > 1:
            break
        streak += 1
    f = feats[drv]
    check(f"Fatigue input trips_24h d{drv} (anchored {ref})", f["trips_last_24h"], len(w24))
    check(f"Fatigue input hours_24h d{drv}", f["hours_driving_last_24h"], round(sum(float(x["d"]) for x in w24) / 60, 2), 0.01)
    check(f"Fatigue input trips_7d d{drv}", f["trips_last_7d"], len(w7))
    check(f"Fatigue input night_trips_7d d{drv}", f["night_trips_last_7d"],
          sum(1 for x in w7 if x["s"].hour >= 22 or x["s"].hour <= 5))
    check(f"Fatigue input consecutive_days d{drv}", f["consecutive_days_active"], streak)

# ---------------------------------------------------------------- demand history (fixed: all dispatched trips)
dm = demand_forecaster.fetch_demand_data(conn)
dm["trip_date"] = dm["trip_date"].astype(str)
for label, lo, hi in [("Aug", "2026-08-01", "2026-09-01"), ("Sep", "2026-09-01", "2026-10-01")]:
    got = int(dm[(dm["trip_date"] >= lo) & (dm["trip_date"] < hi)]["trip_count"].sum())
    check(f"Demand history {label} trips", got,
          one("SELECT COUNT(*) FROM trips t JOIN locations lo ON lo.id = t.origin_id "
              "JOIN locations ld ON ld.id = t.destination_id WHERE t.trip_start >= %s AND t.trip_start < %s",
              (lo, hi)))
for day in ["2026-09-22", "2026-09-29"]:
    check(f"Demand history day {day}", int(dm[dm["trip_date"] == day]["trip_count"].sum()),
          one("SELECT COUNT(*) FROM trips WHERE DATE(trip_start) = %s", (day,)))
check("Demand history days with data", dm["trip_date"].nunique(),
      one("SELECT COUNT(DISTINCT DATE(trip_start)) FROM trips"))
cl = client_demand_forecaster.fetch_client_trip_data_from_db(conn)
check("Client forecast input: one row per trip", len(cl),
      one("SELECT COUNT(*) FROM trips t JOIN customers c ON c.id = t.customer_id JOIN locations lo ON lo.id = t.origin_id "
          "JOIN locations ld ON ld.id = t.destination_id WHERE t.trip_start IS NOT NULL"))
cl["trip_date"] = cl["trip_date"].astype("datetime64[ns]")
prof = client_demand_forecaster.build_client_profiles(cl)
top = cl["client"].value_counts().index[0]
check(f"Client profile total_trips '{top}' (FIXED: trips, was client-day-lane rows)", prof[top]["total_trips"],
      one("SELECT COUNT(*) FROM trips t JOIN customers c ON c.id = t.customer_id JOIN locations lo ON lo.id = t.origin_id "
          "JOIN locations ld ON ld.id = t.destination_id WHERE c.cne_name = %s AND t.trip_start IS NOT NULL", (top,)))
check(f"Client profile top route trips '{top}'", prof[top]["top_routes"][0]["trips"] if prof[top]["top_routes"] else None,
      one("SELECT COUNT(*) n FROM trips t JOIN customers c ON c.id = t.customer_id JOIN locations lo ON lo.id = t.origin_id "
          "JOIN locations ld ON ld.id = t.destination_id WHERE c.cne_name = %s AND t.trip_start IS NOT NULL "
          "GROUP BY lo.name, ld.name ORDER BY n DESC LIMIT 1", (top,)))

# ---------------------------------------------------------------- route preview (backend :8090)
for o, d in LANES:
    for scope in (None, 540):
        tag = f"{o}->{d}" + (" cnr540" if scope else "")
        a = api("/locations/route-stats", origin=o, destination=d, consignor_id=scope)
        cf = " AND t.cnr_id = %s" if scope else ""
        args = (o, d) + ((scope,) if scope else ())
        j = ("FROM trips t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id "
             "WHERE lo.name = %s AND ld.name = %s")
        check(f"Route preview past trips {tag}", a["total_trips"], one(f"SELECT COUNT(*) {j}{cf}", args))
        ext = sql(f"SELECT MIN(trip_duration_minutes) f, MAX(trip_duration_minutes) s, STDDEV_POP(trip_duration_minutes) sd "
                  f"{j} AND trip_duration_minutes > 0{cf}", args)[0]
        check(f"Route preview fastest {tag}", a["fastest_minutes"], ext["f"], 0.01)
        check(f"Route preview slowest {tag}", a["slowest_minutes"], ext["s"], 0.01)
        check(f"Route preview std dev {tag}", a["duration_stddev"], ext["sd"], 0.01)
        last5 = [r["id"] for r in sql(f"SELECT t.id {j}{cf} ORDER BY t.trip_start DESC LIMIT 5", args)]
        check(f"Route preview last 5 trip ids {tag}", [r["id"] for r in a["recent_trips"]], last5)
        rs = a["route_summary"] or {}
        raw = sql(f"SELECT COUNT(*) n, AVG(t.trip_duration_minutes) dur, AVG(t.trip_km) km, AVG(t.avg_speed_kmph) spd, "
                  f"SUM(t.eta_met = 1) / NULLIF(COUNT(t.eta_met), 0) * 100 eta {j} AND {BASE}{cf}", args)[0]
        check(f"Route preview tile trips (route_summary) {tag}", rs.get("trip_count"), raw["n"])
        check(f"Route preview Avg Duration {tag}", rs.get("avg_duration_min"), raw["dur"], 0.01)
        check(f"Route preview Avg Distance {tag}", rs.get("avg_distance_km"), raw["km"], 0.01)
        check(f"Route preview Avg Speed {tag}", rs.get("avg_speed_kmph"), raw["spd"], 0.01)
        check(f"Route preview ETA Success {tag}", rs.get("eta_success_rate"), raw["eta"], 0.01)

# ---------------------------------------------------------------- frontend reads what the API returns
def src(p):
    return (ROOT / p).read_text(encoding="utf-8")

PY = {k: src(f"ml_service/app/models/{k}.py") for k in
      ["anomaly_detector", "sla_predictor", "demand_forecaster", "route_optimizer", "fatigue_predictor",
       "driver_scorer"]}
PAGES = "frontend/src/pages/ml/"
contracts = [
    ("AnomalyScanner", "anomaly_detector", ["trips_scanned", "anomalies_found", "alerts_created",
                                            "severity_breakdown", "top_anomalies", "route", "duration_min",
                                            "route_avg_min", "anomaly_score", "driver_name", "trip_id"]),
    ("SLAPredictor", "sla_predictor", ["on_time_probability", "risk_level", "contributing_factors", "on_time"]),
    ("DemandForecaster", "demand_forecaster", ["next_7_days", "predicted_trips", "total_predicted_week",
                                               "recent_trend", "recent_avg_daily_7d", "historical_avg_daily"]),
    ("RouteOptimizer", "route_optimizer", ["recommended", "segments", "avg_distance_km", "total_duration_min",
                                           "time_aware_estimate_min", "direct_stats", "eta_success_rate",
                                           "stops", "hub_score", "total_trips"]),
    ("FatigueMonitor", "fatigue_predictor", ["summary", "critical_drivers", "high_risk_drivers",
                                             "hours_driving_24h", "trips_24h", "consecutive_days",
                                             "night_trips_7d", "risk_level"]),
]
for page, mod, fields in contracts:
    tsx = src(PAGES + page + ".tsx")
    missing = [f for f in fields if not (re.search(rf"\b{f}\b", tsx) and f'"{f}"' in PY[mod])]
    check(f"Frontend contract {page}: fields read by page AND returned by API, missing", missing, [])
dead = {
    "AnomalyScanner": ["a.origin", "anomaly_reason", "a.trip_duration_minutes", "a.route_avg_duration"],
    "SLAPredictor": ["=== 'yes'", "prob >= 70"],
    "DemandForecaster": ["total_expected_trips_next_7d", "growth_rate", "fleet.trend", "data.trend"],
    "RouteOptimizer": ["recommended_distance_km", "time_to_travel_minutes", "efficiency_score", "hub_analysis"],
    "FatigueMonitor": ["night_trips_ratio", "hours_driving_7d", "&gt;11 hours", "Real-time"],
    "DriverScorer": ["(v as number) * 100", "Score 80+"],
    "ETAPredictor": ["R2: 0.92", "500K", "43%"],
}
for page, toks in dead.items():
    tsx = src(PAGES + page + ".tsx")
    check(f"Frontend {page}: stale field names / claims present", [t for t in toks if t in tsx], [])
check("Driver Scorer legend bins match code bins [-1,35,55,75,101]",
      "bins=[-1, 35, 55, 75, 101]" in PY["driver_scorer"] and "Score above 75" in src(PAGES + "DriverScorer.tsx"), True)

from ml_service.app.training.train_pipeline import TRAINING_TIERS, MODEL_REGISTRY  # noqa: E402
reg = src(PAGES + "ModelRegistry.tsx")
for tier in ("daily", "weekly"):
    page_models = re.search(rf"{tier}: {{[^}}]*models: \[([^\]]*)\]", reg).group(1)
    check(f"Registry tier card '{tier}' = TRAINING_TIERS", re.findall(r"'(\w+)'", page_models), TRAINING_TIERS[tier]["models"])
check("Registry tier card 'monthly' = all models", "All 9 models" in reg and len(TRAINING_TIERS["monthly"]["models"]), len(MODEL_REGISTRY))

conn.close()
done()
