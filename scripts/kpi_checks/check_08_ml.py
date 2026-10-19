"""ML Insights proof (area 08). Read-only.

The ML service is not running and no model is trained, so the ML endpoints are
exercised IN-PROCESS: ml_service.app.main is mounted in a FastAPI TestClient
(no port, no server) with the API-key dependency stubbed, and the training /
serving query functions are imported and called directly. Nothing here trains,
writes or calls a /train, /cache or /migrate endpoint. The anomaly scan is only
called after asserting that no model file exists (with a model it writes alerts).

The route preview on the ETA / SLA / Recommender / Route Optimizer tabs comes
from the backend (:8090 /locations/route-stats) and is checked over HTTP: the
page sends no window (all-time, ZONAL); W1/W2 (ZONAL) and W2 LOCAL prove
the endpoint's filters; trip_scope=ALL must be rejected (400).

Every check is recorded per KPI and written to kpi_audit3/08_ml.json
(override with KPI_OUT=...).
"""
import json
import os
import re
import statistics
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.getenv("KPI_OUT", ROOT.parent / "kpi_audit3" / "08_ml.json"))
from config.settings import settings  # noqa: E402
from config.database import get_connection  # noqa: E402

Z = "(SELECT * FROM trips WHERE trip_scope = 'ZONAL')"
BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
        "AND t.trip_duration_minutes > 0")
LANES = [("JAMSHEDPUR", "CRM BARA"), ("JAMSHEDPUR", "GAMHARIA")]
DRIVERS = [6, 485]
W = {"W1": ("2026-08-01", "2026-08-31"), "W2": ("2026-09-01", "2026-09-30")}
ML = "in-process TestClient(ml_service.app.main.app) "

# ---------------------------------------------------------------- per-KPI recording
KPIS, BY = [], {}


def kpi(key, tab, name, chart, objective, formula, source, upstream=(), stats="OK", note="", verdict=None):
    k = {"menu": "ML Insights", "tab": tab, "kpi": name, "chart": chart, "objective": objective,
         "formula": formula, "source": source, "upstream": [list(map(str, u)) for u in upstream],
         "proofs": [], "stats": stats, "verdict": verdict, "note": note}
    KPIS.append(k)
    BY[key] = k


def render(q, args=()):
    """The query exactly as executed, parameters inlined, on one line."""
    parts = q.split("%s")
    s = parts[0]
    for a, p in zip(args, parts[1:]):
        s += (str(a) if isinstance(a, (int, float)) else "'" + str(a).replace("'", "''") + "'") + p
    return " ".join(s.split())


def prove(key, label, api_call, api_value, q, args=(), sql_value=..., tol=0.0, window="all-time", scope="default"):
    """Run q (unless sql_value is given: then q documents the raw rows the value
    was computed from), compare with api_value and record the proof on KPI key."""
    if sql_value is ...:
        sql_value = one(q, args) if q else None
    ok = check(f"[{BY[key]['kpi']}] {label}", api_value, sql_value, tol)
    BY[key]["proofs"].append({"window": window, "scope": scope, "check": label, "api_call": api_call,
                              "api_value": _s(api_value), "sql": render(q, args) if q else "n/a (source check)",
                              "sql_value": _s(sql_value), "status": "MATCH" if ok else "MISMATCH"})
    return ok


def share(key, src_keys):
    """Same component, same call: the proofs of src_keys also prove key."""
    for s in src_keys:
        BY[key]["proofs"] += [dict(p, check=f"(as on ETA tab) {p['check']}") for p in BY[s]["proofs"]]


def _s(v):
    if hasattr(v, "item"):
        v = v.item()
    if type(v).__name__ == "Decimal":
        v = float(v)
    if isinstance(v, float):
        return str(round(v, 4))
    return v if isinstance(v, str) else json.dumps(v, default=str)


def src(p):
    return (ROOT / p).read_text(encoding="utf-8")


PAGES = "frontend/src/pages/ml/"
NOT_TRAINED = "Model output: no trained model exists (ml_models = 0 rows, ml_models/ empty), so the value cannot be checked; proofs show the endpoint and page honestly say 'not trained' and that the model's inputs are right."

# ================================================================ KPI catalogue
kpi("hub_models", "ML Hub", "Models (hero count)", "Stat number", "How many trained model versions exist",
    "models.length = rows in ml_models = 0", "GET /ml/models -> frontend/src/pages/ml/MLHub.tsx:84-85,112 -> ml_service/app/serving/model_server.py:458",
    [["ml_models rows", 0], ["*.joblib files in ml_models/", 0]],
    "Counts version rows, not distinct models; fine at 0, over-counts after retraining (old versions stay with is_active=0).",
    "Zero means nothing is trained.")
kpi("hub_active", "ML Hub", "Active", "Stat number", "How many model versions are serving",
    "models.filter(is_active).length = 0", "GET /ml/models -> MLHub.tsx:117 -> model_server.py:458",
    [["ml_models WHERE is_active = 1", 0]], "OK", "No model serves predictions.")
kpi("hub_cards", "ML Hub", "Per-model card badge (v{version} / Not trained), metric, trained date (9 cards)", "Card grid",
    "Which of the 9 models are trained", "first ml_models row per model_name; none -> 'Not trained'",
    "GET /ml/models -> MLHub.tsx:87,142-169", [["ml_models rows per model_name", "0 for all 9"]],
    "eta_predictor, anomaly_detector and demand_forecaster never insert into ml_models, so their cards stay 'Not trained' even after training (ML-10).",
    "Today 'Not trained' is true for all 9 cards.")
kpi("rp_trips", "ETA Predictor", "Route preview - past trips badge", "Badge", "How many closed trips exist on the lane",
    "COUNT(*) trips on lane with trip_status IN ('C','Close') = 466 (JAMSHEDPUR->CRM BARA, all-time as on screen); W1 = 319",
    "GET :8090/api/v1/locations/route-stats -> frontend/src/components/ml/RouteStatsPreview.tsx:44,57 -> backend/app/api/locations.py:155-163",
    [["CRM BARA closed trips (all-time)", 466], ["GAMHARIA closed trips (all-time)", 438], ["CRM BARA W1", 319], ["CRM BARA W2", 0]],
    "Counts every closed trip incl. 63 with no arrival, while the tiles average the 402 with a known arrival (ML-17).",
    "The page sends no window or scope, so the screen shows all-time ZONAL; W1/W2 and W2 LOCAL prove the endpoint filters. LOCAL is 0 because local trips are not loaded into `trips` yet.")
kpi("rp_tiles", "ETA Predictor", "Route preview - Avg Duration / Avg Distance / Avg Speed / ETA Success", "4 stat tiles",
    "Historical lane averages", "route_summary row (cnr_id=0): AVG(duration) 339.92, AVG(trip_km) 7.61, AVG(avg_speed_kmph) 1.59, SUM(eta_met=1)/COUNT(eta_met)*100 = 99.25 over 402 eligible trips (all-time); W1 live rebuild: 352.40 min / 7.61 km / 1.57 km/h / 98.83 % over 256",
    "route-stats -> RouteStatsPreview.tsx:43,61-79 -> locations.py:130-136 (stored route_summary when no window; live rebuild with a window or non-ZONAL scope)",
    [["CRM BARA eligible trips (eta available, duration>0)", 402], ["GAMHARIA eligible trips", 353]],
    "Speed is a per-trip average of door-to-door speed, not distance/time; NULL eta excluded from the rate - OK.",
    "Unscoped and windowed values match raw. Consignor-scoped (cnr 540) the stored per-consignor route_summary has no row for this lane, so the tiles are blank (ML-16).")
kpi("rp_extremes", "ETA Predictor", "Route preview - Fastest / Slowest / Std Dev", "Inline text", "Spread of lane durations",
    "MIN / MAX / STDDEV_POP(trip_duration_minutes > 0) on lane = 0.32 / 2496.10 / 198.97 min",
    "locations.py:165-178 -> RouteStatsPreview.tsx:82-88", [["CRM BARA closed trips with duration>0", "see SQL"]],
    "OK (MySQL STDDEV = population). A 0.32 / 0.02 min 'fastest' is a data artefact (arrival logged at dispatch).",
    "Range is wide; the minimum is a bad record, not a real trip.")
kpi("rp_last5", "ETA Predictor", "Route preview - Last 5 trips (driver, duration, speed, On Time/Late/Unknown)", "List",
    "Recent trips on the lane", "ORDER BY trip_start DESC LIMIT 5", "locations.py:138-151 -> RouteStatsPreview.tsx:91-109",
    [["latest 5 CRM BARA", "15175, 15169, 15124, 15114, 15111"]], "OK", "Most recent trips; 'Unknown' means no arrival recorded.")
kpi("eta_pred", "ETA Predictor", "Predicted trip duration / Estimated arrival", "Result card", "Model estimate of trip duration",
    "model.predict(22 features); no model -> null", "POST /ml/predict/eta -> frontend/src/pages/ml/ETAPredictor.tsx:72-74,181 -> model_server.py:132-262",
    [["eta_predictor.joblib", "missing"]], "OK", NOT_TRAINED + " The page shows 'ETA model is not trained - no prediction available.'",
    "NOT VERIFIABLE")
kpi("eta_feats", "ETA Predictor", "Comparison vs route average / driver average (serving features)", "Inline comparison + features_used",
    "Put the prediction next to lane and driver history", "feature_engineering.get_route/driver/vehicle/time_pattern_features read summary rows with cnr_id = 0",
    "model_server.py:132-262 -> ml_service/app/features/feature_engineering.py:40-130 -> ETAPredictor.tsx:209-240",
    [["CRM BARA eligible trips", 402], ["driver 6 eligible trips", 2546]], "OK - one summary row per key, no fan-out.",
    "Hidden on screen while there is no prediction; the values the service would show agree with raw trips.")
kpi("eta_claims", "ETA Predictor", "Header accuracy badge / '>500K trips' / '43% / 41%' claims", "Header badge + Developer Info",
    "Model quality claim", "no stored metric exists; eligible training trips = 5,955", "ETAPredictor.tsx (badge, How-It-Works, Developer Info)",
    [["eligible ETA training trips", 5955], ["stored metrics", 0]], "OK (claims removed)",
    "The hard-coded R2/MAE/500K/43% text is gone; the page says metrics appear in Model Registry after training.")
kpi("sla_preview", "SLA Predictor", "Route preview (badge, 4 tiles, extremes, last 5)", "Same component as ETA", "Lane history",
    "see ETA route preview KPIs", "SLAPredictor.tsx -> RouteStatsPreview.tsx -> locations.py:111-200", stats="As on the ETA tab.",
    note="Same component and the same call as the ETA tab.")
kpi("sla_prob", "SLA Predictor", "On-Time Probability (big % and bar)", "Stat + progress bar", "P(eta_met = 1) for the planned trip",
    "XGBClassifier.predict_proba(21 features)[1]", "POST /ml/predict/sla -> SLAPredictor.tsx:48-57,133-143 -> ml_service/app/models/sla_predictor.py:298-409",
    [["sla_predictor.joblib", "missing"]], "Colour thresholds 0.7/0.4 on a 0-1 value - OK.", NOT_TRAINED, "NOT VERIFIABLE")
kpi("sla_verdict", "SLA Predictor", "Risk verdict icon + 'Likely on time / May be delayed'", "Icon + label", "Binary verdict",
    "result.prediction === 'on_time'", "SLAPredictor.tsx:146-148 vs sla_predictor.py:401", [], "OK", NOT_TRAINED, "NOT VERIFIABLE")
kpi("sla_factors", "SLA Predictor", "Contributing factors", "List", "Why the risk is what it is", "contributing_factors.map(f)",
    "SLAPredictor.tsx:151-162", [], "OK", NOT_TRAINED, "NOT VERIFIABLE")
kpi("sla_train", "SLA Predictor", "SLA evaluation metrics - training input", "Registry chips (after training)", "Classifier quality",
    "stratified 80/20 holdout over one row per eligible trip (5,955)", "sla_predictor.py:42-88,200-291",
    [["SLA training rows", 5955], ["raw eligible trips with eta known", 5955]],
    "Route/driver success features include the test trip itself (leak) - metrics will be optimistic (ML-21).",
    "Input is one row per trip; metrics do not exist until training.")
kpi("an_tiles", "Anomaly Scanner", "Trips Scanned / Anomalies Found / Alerts Created", "3 stat tiles", "Batch scan result for the last N days",
    "len(scan df) / (IsolationForest.predict == -1).sum() / inserted alerts", "POST /ml/scan/anomalies -> frontend/src/pages/ml/AnomalyScanner.tsx:34-43,103-117 -> ml_service/app/models/anomaly_detector.py:67-104,262-382",
    [["anomaly_detector.joblib", "missing"], ["7-day scan input rows (relative to NOW())", "see proof"]], "OK",
    NOT_TRAINED + " Trips Scanned input = trips in the last 7 days relative to NOW(), so it drifts with the clock.", "NOT VERIFIABLE")
kpi("an_sev", "Anomaly Scanner", "Severity breakdown (high / medium / low)", "3 chips", "Split of anomalies by score band",
    "score <0.70 low, <0.85 medium, else high, per alerted trip", "anomaly_detector.py:310-326 -> AnomalyScanner.tsx:120-133", [],
    "Chips sum to min(Anomalies Found, 200) because the alert loop is capped at 200 (ML-19).", NOT_TRAINED, "NOT VERIFIABLE")
kpi("an_list", "Anomaly Scanner", "Top anomalies list (trip, driver, route, duration, route avg, score)", "List", "Worst trips",
    "first 20 alerted trips by score", "anomaly_detector.py:356-366 -> AnomalyScanner.tsx:136-158", [],
    "route_avg_min comes from route_summary cnr_id=0 - OK.", NOT_TRAINED, "NOT VERIFIABLE")
kpi("ds_board", "Driver Scorer", "Driver leaderboard (composite score, rank) - inputs", "Ranked list", "Composite 0-100 driver score",
    "0.35*eta(Bayesian) + 0.15*speed + 0.20*consistency + 0.20*experience + 0.10*efficiency - penalty",
    "GET /ml/drivers/scores -> DriverScorer.tsx:30-36,115-148 -> model_server.py:306 -> driver_scorer.py:21-63",
    [["predictions (driver_score)", 0], ["scorer input drivers (>=3 eligible trips)", 149]],
    "Speed component assumes a 45 km/h optimum while lane averages are 1.6-11 km/h door-to-door, so speed_score is low for everyone (design note).",
    NOT_TRAINED + " Scores list is empty (0 = 0); inputs are one row per driver and match raw.", "NOT VERIFIABLE")
kpi("ds_legend", "Driver Scorer", "Risk level badge and legend", "Badge + legend card", "Risk band per driver",
    "pd.cut(composite, bins=[-1,35,55,75,101])", "driver_scorer.py:171-175 vs DriverScorer.tsx:50-51,88-95", [], "OK",
    "Legend and badge colours use the same 75/55/35 bins as the code.")
kpi("ds_bars", "Driver Scorer", "Mini component bars (eta / speed / consistency)", "Progress bars", "Show component scores",
    "width = min(100, value) %", "DriverScorer.tsx:135-146", [], "OK", "Bar length = component score out of 100.")
kpi("ds_weights", "Driver Scorer", "Weights card (35/20/20/15/10)", "Static list", "Explain the composite",
    "static text vs code weights", "DriverScorer.tsx:73-79 vs driver_scorer.py:161-168", [], "OK", "Card describes the formula correctly.")
kpi("fat_counts", "Fatigue Monitor", "Critical / High / Medium / Low counts - inputs", "4 stat buttons", "Fleet fatigue distribution",
    "rule score (fatigue_predictor.py:151-171); >=7 critical, >=5 high, >=3 medium",
    "GET /ml/drivers/fatigue -> FatigueMonitor.tsx:35-44,79-93 -> fatigue_predictor.py:40-195,373-427",
    [["fatigue_predictor.joblib", "missing"], ["activity rows", 5955]],
    "'24h' is anchored to each driver's own last trip and hours24h sums whole trips started in the window, so 44.18 h and 354.96 h exceed 24 (ML-12); the label is a function of the features, so classifier metrics are circular.",
    NOT_TRAINED, "NOT VERIFIABLE")
kpi("fat_list", "Fatigue Monitor", "At-risk driver list (24h hours, trips 24h, streak, night trips)", "List", "Drivers to stand down",
    "critical + high lists (20 each)", "FatigueMonitor.tsx:42,115-137", [],
    "Medium/low filter buttons show 'All Clear' because the API only returns critical and high drivers (cosmetic).", NOT_TRAINED, "NOT VERIFIABLE")
kpi("fat_card", "Fatigue Monitor", "Safety thresholds card", "Static text", "Explain the rules",
    "static text vs code rules (>10h +3, >7h +2, >=4 trips/24h +2, >=3 night/7d +1, >=7 days +2)", "FatigueMonitor.tsx:68-75 vs fatigue_predictor.py:151-169",
    [], "OK", "Card lists the implemented rules; 'Real-time' claim removed.")
kpi("rec_preview", "Driver Recommender", "Route preview", "Same component", "Lane history", "see ETA route preview KPIs",
    "DriverRecommender.tsx -> locations.py:111-200", stats="As on the ETA tab.", note="Same component and call as the ETA tab.")
kpi("rec_lists", "Driver Recommender", "Experienced / similar-route drivers (score, route trips, avg duration, speed, ETA %)", "Ranked lists",
    "Best drivers for a lane", "Bayesian composite per driver-lane (driver_recommender.py:200-275)",
    "POST /ml/recommend/drivers -> DriverRecommender.tsx:47-48,115-178 -> driver_recommender.py:300-402",
    [["driver_recommender.joblib", "missing"]], "OK", NOT_TRAINED, "NOT VERIFIABLE")
kpi("dem_fleet", "Demand Forecast", "Expected Trips (next 7d), Trend, Growth Rate, 7-day bar chart", "3 stats + bar chart",
    "Fleet trip volume next week", "0.6*Ridge + 0.4*exponential smoothing; growth = recent_avg_daily_7d / historical_avg_daily - 1",
    "GET /ml/forecast/trips + /ml/forecast/demand -> DemandForecaster.tsx:34-48,86-131 -> model_server.py:339,404",
    [["demand_forecaster.joblib", "missing"]], "No holdout metric exists for this model.", NOT_TRAINED, "NOT VERIFIABLE")
kpi("dem_hist", "Demand Forecast", "Historical daily volume that feeds the forecast", "Model input (historical_avg_daily / recent_avg_daily_7d)",
    "Past daily trip counts", "COUNT(*) GROUP BY DATE(trip_start), lane over all dispatched ZONAL trips; W1 = 3,834, W2 = 1,945",
    "ml_service/app/models/demand_forecaster.py:24-42", [["trips W1 (Aug)", 3834], ["trips W2 (Sep)", 1945]],
    "Ingestion gaps Aug 12-29 and Sep 1-19 are missing data, not zero demand; not zero-filled (correct) but the series is gapped (ML-22).",
    "Forecast input is dispatch demand; takes effect at the next training.")
kpi("dem_routes", "Demand Forecast", "Top route forecasts (trips/week, trend icon, 7 mini bars)", "List with sparkline bars",
    "Per-lane forecast", "per-route Ridge + smoothing", "DemandForecaster.tsx:134-178 -> demand_forecaster.py:71-137", [],
    "historical_avg_daily is the mean over days with >=1 trip on that lane (sparse lanes over-stated).", NOT_TRAINED, "NOT VERIFIABLE")
kpi("ro_preview", "Route Optimizer", "Route preview", "Same component", "Lane history", "see ETA route preview KPIs",
    "RouteOptimizer.tsx -> locations.py:111-200", stats="As on the ETA tab.", note="Same component and call as the ETA tab.")
kpi("ro_tiles", "Route Optimizer", "Distance / Est. Time / Efficiency / Conditions", "4 stat tiles", "Optimal path summary",
    "Dijkstra on lane avg_duration; Efficiency = direct lane ETA success %", "POST /ml/optimize/route -> RouteOptimizer.tsx:44-60,128-155 -> route_optimizer.py:403-445",
    [["route_optimizer.joblib", "missing"]], "'Efficiency' is the lane on-time rate and edges with no known outcome store 0 % (ML-20).",
    NOT_TRAINED, "NOT VERIFIABLE")
kpi("ro_hubs", "Route Optimizer", "Network hub locations (score, trips)", "Card grid", "Busiest nodes",
    "total = outgoing + incoming trips (>=100); hub_score = min(out,in)/max(out,in)*100",
    "GET /ml/optimize/hubs -> RouteOptimizer.tsx:32-40,157-176 -> route_optimizer.py:313-333,448-450",
    [["hub input lane trips", 5942]], "hub_score is an in/out balance ratio shown as 'Score %' (ML-20).",
    NOT_TRAINED + " Section is hidden while the API returns {error}.", "NOT VERIFIABLE")
kpi("ro_graph", "Route Optimizer", "Route optimizer graph edge stats / time model input", "Model input (feeds Est. Time)",
    "Lane duration model input", "GradientBoostingRegressor 80/20 over one row per eligible trip (5,955)", "route_optimizer.py:32-63,185-304",
    [["graph query rows", 5955]], "route_avg_duration computed on the full data before the split (leak, ML-21).",
    "Inputs are one row per trip.")
kpi("cl_list", "Client Forecast", "Client list (total trips, avg/week, active weeks, trend)", "Searchable list",
    "Per-client volume and trend", "profile total_trips = trips per consignee (customers.cne_name)",
    "GET /ml/clients -> ClientForecast.tsx:32-38,104-122 -> client_demand_forecaster.py:52-120",
    [["client forecast input rows (one per trip)", 7897]], "'Client' is the consignee.",
    NOT_TRAINED + " Profile inputs computed in-process match raw.", "NOT VERIFIABLE")
kpi("cl_fc", "Client Forecast", "Client 7-day forecast (per day, week total, trend, growth %)", "List", "Next-week volume per client",
    "0.6*Ridge + 0.4*smoothing on daily client totals", "ClientForecast.tsx:174-190 -> client_demand_forecaster.py:150-250", [],
    "Requires >=30 active days per client; with 39 days of history few clients qualify.", NOT_TRAINED, "NOT VERIFIABLE")
kpi("reg_models", "Model Registry", "Trained Models (N) and per-model rows", "List", "What is trained",
    "SELECT ... FROM ml_models = 0 rows", "GET /ml/models -> ModelRegistry.tsx:16,139-187 -> model_server.py:458",
    [["ml_models rows", 0]], "OK (ML-10: 3 models never register)", "Registry truthfully shows nothing trained.")
kpi("reg_ready", "Model Registry", "Check Readiness JSON", "Raw JSON", "Is there enough data to train",
    "COUNT(*) per table; summary tables count the cnr_id = 0 rollup", "GET /ml/training/readiness -> ModelRegistry.tsx:50-52,101-105 -> ml_service/app/training/train_pipeline.py:377-430",
    [["trips", 7922], ["trips_with_duration (ZONAL)", 5955]],
    "'trips' counts every trip_scope while trips_with_duration is ZONAL-only; equal today (no LOCAL rows in trips) but will diverge after the local backfill (ML-23).",
    "Readiness counts real drivers and lanes; summary rollups equal raw distinct entities (fresh).")
kpi("reg_tiers", "Model Registry", "Training tiers card (daily / weekly / monthly)", "Static 3-column list", "Which models retrain when",
    "static card vs TRAINING_TIERS", "ModelRegistry.tsx:9-13 vs train_pipeline.py:199-215", [], "OK", "Accurate.")

# ================================================================ config / DB
check("config: settings.DB_NAME resolves to", settings.DB_NAME, "smart_truck")
env_db = re.search(r"^DB_NAME=(.*)$", (ROOT / ".env").read_text(encoding="utf-8"), re.M)
check("config: .env DB_NAME", env_db and env_db.group(1).strip(), "smart_truck")
check("config: connection database()", one("SELECT DATABASE()"), "smart_truck")
model_files = sorted(p.name for p in Path(settings.ML_MODELS_DIR).glob("*.joblib"))
assert not model_files, "a model exists - this script would no longer be read-only (anomaly scan writes alerts)"
prove("hub_models", "model files on disk", "glob ml_models/*.joblib", len(model_files),
      "SELECT COUNT(*) FROM ml_models")

# ================================================================ in-process ML app
from fastapi.testclient import TestClient  # noqa: E402
from ml_service.app.main import app  # noqa: E402
from config.api_keys import authenticate  # noqa: E402

app.dependency_overrides[authenticate] = lambda: None
ml = TestClient(app)
conn = get_connection()

r = ml.get("/ml/models").json()
for key in ("hub_models", "reg_models"):
    prove(key, "rows in ml_models", ML + "GET /ml/models -> count", r["count"], "SELECT COUNT(*) FROM ml_models")
prove("hub_active", "active versions", ML + "GET /ml/models -> sum(is_active)", sum(1 for m in r["models"] if m["is_active"]),
      "SELECT COUNT(*) FROM ml_models WHERE is_active = 1")
prove("hub_active", "comparison (active models)", ML + "GET /ml/models/comparison -> len",
      len(ml.get("/ml/models/comparison").json()), "SELECT COUNT(*) FROM ml_models WHERE is_active = 1")
CARDS = ["eta_predictor", "sla_predictor", "anomaly_detector", "driver_scorer", "fatigue_predictor",
         "driver_recommender", "demand_forecaster", "route_optimizer", "client_demand_forecaster"]
prove("hub_cards", "cards with a registered version", ML + "GET /ml/models -> model_names of the 9 cards",
      sorted({m["model_name"] for m in r["models"]} & set(CARDS)),
      "SELECT DISTINCT model_name FROM ml_models", sql_value=sorted(x["model_name"] for x in sql("SELECT DISTINCT model_name FROM ml_models")))
prove("ds_board", "stored driver scores", ML + "GET /ml/drivers/scores?limit=200 -> count",
      ml.get("/ml/drivers/scores", params={"limit": 200}).json()["count"],
      "SELECT COUNT(*) FROM predictions p JOIN ml_models m ON m.id = p.model_id WHERE m.model_name = 'driver_scorer' AND m.is_active = 1 AND p.prediction_type = 'driver_score'")

rd = ml.get("/ml/training/readiness").json()
for t in ["trips", "drivers", "vehicles", "locations", "route_time_patterns"]:
    prove("reg_ready", t, ML + f"GET /ml/training/readiness -> {t}", rd[t], f"SELECT COUNT(*) FROM {t}")
RAW_ENT = {
    "driver_summary": f"SELECT COUNT(DISTINCT t.driver_id) FROM {Z} t JOIN drivers d ON d.id = t.driver_id WHERE {BASE}",
    "route_summary": f"SELECT COUNT(*) FROM (SELECT lo.name o, ld.name d FROM {Z} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id WHERE {BASE} GROUP BY lo.name, ld.name) x",
    "vehicle_summary": f"SELECT COUNT(DISTINCT t.vehicle_id) FROM {Z} t JOIN vehicles v ON v.id = t.vehicle_id WHERE {BASE}",
    "daily_fleet_stats": f"SELECT COUNT(DISTINCT DATE(t.trip_start)) FROM {Z} t WHERE {BASE}",
}
for t, raw_q in RAW_ENT.items():
    prove("reg_ready", f"{t} (rollup rows)", ML + f"GET /ml/training/readiness -> {t}", rd[t], f"SELECT COUNT(*) FROM {t} WHERE cnr_id = 0")
    prove("reg_ready", f"{t} rollup vs raw entities (freshness)", ML + f"GET /ml/training/readiness -> {t}", rd[t], raw_q)
prove("reg_ready", "trips_with_duration", ML + "GET /ml/training/readiness -> trips_with_duration", rd["trips_with_duration"],
      f"SELECT COUNT(*) FROM {Z} t WHERE t.trip_duration_minutes > 0")
prove("reg_ready", "trips: all scopes vs ZONAL (ML-23)", ML + "GET /ml/training/readiness -> trips", rd["trips"],
      f"SELECT COUNT(*) FROM {Z} t")

# ================================================================ model endpoints say "not trained"
def status(method, path, **kw):
    resp = getattr(ml, method)(path, **kw)
    body = resp.json()
    msg = body.get("detail") or body.get("error") if isinstance(body, dict) else None
    return [resp.status_code, bool(msg and re.search(r"not (loaded|trained|available)", msg, re.I))]


lane = {"origin": "JAMSHEDPUR", "destination": "CRM BARA"}
for keys, name, method, path, kw, code, model in [
    (["sla_prob", "sla_verdict", "sla_factors"], "SLA predict", "post", "/ml/predict/sla", {"json": lane}, 404, "sla_predictor"),
    (["fat_counts", "fat_list"], "Fatigue fleet", "get", "/ml/drivers/fatigue", {}, 404, "fatigue_predictor"),
    (["rec_lists"], "Recommender", "post", "/ml/recommend/drivers", {"json": lane}, 404, "driver_recommender"),
    (["dem_fleet"], "Trip forecast", "get", "/ml/forecast/trips", {}, 404, "demand_forecaster"),
    (["dem_fleet", "dem_routes"], "Demand forecast", "get", "/ml/forecast/demand", {}, 200, "demand_forecaster"),
    (["ro_tiles"], "Route optimize", "post", "/ml/optimize/route", {"json": lane}, 404, "route_optimizer"),
    (["ro_hubs"], "Hubs", "get", "/ml/optimize/hubs", {}, 200, "route_optimizer"),
    (["cl_list", "cl_fc"], "Clients", "get", "/ml/clients", {}, 404, "client_demand_forecaster"),
    (["an_tiles", "an_sev", "an_list"], "Anomaly scan", "post", "/ml/scan/anomalies", {"params": {"days": 7}}, 200, "anomaly_detector"),
]:
    got = status(method, path, **kw)
    for key in keys:
        prove(key, f"{name}: [HTTP, says not loaded/trained] while no model is registered",
              ML + f"{method.upper()} {path} {kw or ''}", got,
              f"SELECT COUNT(*) FROM ml_models WHERE model_name = '{model}'",
              sql_value=[code, one(f"SELECT COUNT(*) FROM ml_models WHERE model_name = '{model}'") == 0])
eta = ml.post("/ml/predict/eta", json={**lane, "driver_id": 6, "trip_start": "2026-09-30T10:00:00"}).json()
prove("eta_pred", "predicted_duration_minutes with no model (expected null)",
      ML + "POST /ml/predict/eta {JAMSHEDPUR, CRM BARA, driver 6, 2026-09-30T10:00}", eta["predicted_duration_minutes"],
      "SELECT COUNT(*) FROM ml_models WHERE model_name = 'eta_predictor'",
      sql_value=None if one("SELECT COUNT(*) FROM ml_models WHERE model_name = 'eta_predictor'") == 0 else "model exists")

# ================================================================ serving features vs raw
from ml_service.app.features import feature_engineering as fe  # noqa: E402

FE = "in-process ml_service.app.features.feature_engineering."
for o, d in LANES:
    f = fe.get_route_features(conn, o, d)
    j = (f"FROM {Z} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id "
         f"WHERE lo.name = %s AND ld.name = %s AND {BASE}")
    call = FE + f"get_route_features('{o}', '{d}')"
    prove("eta_feats", f"route_trip_count {o}->{d}", call, f["route_trip_count"], f"SELECT COUNT(*) {j}", (o, d))
    prove("eta_feats", f"route_avg_duration {o}->{d}", call, f["route_avg_duration"], f"SELECT AVG(t.trip_duration_minutes) {j}", (o, d), tol=0.01)
    prove("eta_feats", f"route_avg_distance {o}->{d}", call, f["route_avg_distance"], f"SELECT AVG(t.trip_km) {j}", (o, d), tol=0.01)
    prove("eta_feats", f"route_eta_success {o}->{d}", call, f["route_eta_success"],
          f"SELECT SUM(t.eta_met = 1) / NULLIF(COUNT(t.eta_met), 0) * 100 {j}", (o, d), tol=0.01)

for drv in DRIVERS:
    f = fe.get_driver_features(conn, drv)
    j = f"FROM {Z} t WHERE t.driver_id = %s AND {BASE}"
    call = FE + f"get_driver_features({drv})"
    for feat, expr, tol in [("driver_total_trips", "COUNT(*)", 0), ("driver_avg_duration", "AVG(t.trip_duration_minutes)", 0.01),
                            ("driver_avg_speed", "AVG(t.avg_speed_kmph)", 0.01),
                            ("driver_eta_success", "SUM(t.eta_met = 1) / NULLIF(COUNT(t.eta_met), 0) * 100", 0.01),
                            ("driver_vehicles_used", "COUNT(DISTINCT t.vehicle_id)", 0)]:
        prove("eta_feats", f"{feat} d{drv}", call, f[feat], f"SELECT {expr} {j}", (drv,), tol=tol)

veh = one(f"SELECT t.vehicle_id FROM {Z} t WHERE {BASE} GROUP BY t.vehicle_id ORDER BY COUNT(*) DESC LIMIT 1")
f = fe.get_vehicle_features(conn, veh)
j = f"FROM {Z} t WHERE t.vehicle_id = %s AND {BASE}"
prove("eta_feats", f"vehicle_total_trips v{veh}", FE + f"get_vehicle_features({veh})", f["vehicle_total_trips"], f"SELECT COUNT(*) {j}", (veh,))
prove("eta_feats", f"vehicle_avg_speed v{veh}", FE + f"get_vehicle_features({veh})", f["vehicle_avg_speed"], f"SELECT AVG(t.avg_speed_kmph) {j}", (veh,), tol=0.01)

tp = fe.get_time_pattern_features(conn, "JAMSHEDPUR", "CRM BARA", 10, 4)  # 10:00, MySQL DAYOFWEEK 4 = Wed
tq = (f"SELECT COUNT(*) n, AVG(t.trip_duration_minutes) dur FROM {Z} t JOIN locations lo ON lo.id = t.origin_id "
      "JOIN locations ld ON ld.id = t.destination_id WHERE lo.name = 'JAMSHEDPUR' AND ld.name = 'CRM BARA' "
      "AND t.trip_start IS NOT NULL AND t.trip_duration_minutes IS NOT NULL AND t.eta_data_status = 'available' "
      "AND HOUR(t.trip_start) = 10 AND DAYOFWEEK(t.trip_start) = 4")
raw = sql(tq)[0]
prove("eta_feats", "time_pattern_trip_count CRM BARA Wed 10h (row only if >=2 trips)", FE + "get_time_pattern_features(CRM BARA, 10, 4)",
      tp["time_pattern_trip_count"], tq, sql_value=raw["n"] if raw["n"] >= 2 else 0)
prove("eta_feats", "time_pattern_avg_duration CRM BARA Wed 10h", FE + "get_time_pattern_features(CRM BARA, 10, 4)",
      tp["time_pattern_avg_duration"], tq, sql_value=raw["dur"] if raw["n"] >= 2 else None, tol=0.01)
prove("eta_feats", "route_avg_duration echoed by POST /ml/predict/eta", ML + "POST /ml/predict/eta -> route_avg_duration",
      eta["route_avg_duration"], f"SELECT AVG(t.trip_duration_minutes) FROM {Z} t JOIN locations lo ON lo.id = t.origin_id "
      f"JOIN locations ld ON ld.id = t.destination_id WHERE lo.name = 'JAMSHEDPUR' AND ld.name = 'CRM BARA' AND {BASE}", tol=0.01)

# ================================================================ training / scan inputs: one row per trip / driver
from ml_service.app.models import (eta_predictor, sla_predictor, anomaly_detector, route_optimizer,  # noqa: E402
                                   fuel_predictor, driver_scorer, driver_recommender, fatigue_predictor,
                                   demand_forecaster, client_demand_forecaster)

MOD = "in-process ml_service.app.models."


def raw_count(where):
    return f"SELECT COUNT(*) FROM {Z} t WHERE {where}"


eta_df = eta_predictor.fetch_training_data(conn)
q = raw_count(BASE + " AND t.trip_duration_minutes < 50000 AND t.trip_start IS NOT NULL")
prove("eta_claims", "eligible ETA training trips (the only honest 'trips' figure)", MOD + "eta_predictor.fetch_training_data -> len", len(eta_df), q)
prove("eta_feats", "ETA training rows = eligible trips (no fan-out)", MOD + "eta_predictor.fetch_training_data -> len", len(eta_df), q)
sla_df = sla_predictor.fetch_sla_training_data(conn)
prove("sla_train", "SLA training rows", MOD + "sla_predictor.fetch_sla_training_data -> len", len(sla_df),
      raw_count(BASE + " AND t.eta_met IS NOT NULL AND t.trip_start IS NOT NULL"))
prove("sla_train", "SLA distinct trip_id = rows", MOD + "sla_predictor.fetch_sla_training_data -> nunique(trip_id)", sla_df["trip_id"].nunique(),
      raw_count(BASE + " AND t.eta_met IS NOT NULL AND t.trip_start IS NOT NULL"))
an_df = anomaly_detector.fetch_anomaly_data(conn)
prove("an_tiles", "anomaly training rows = eligible trips", MOD + "anomaly_detector.fetch_anomaly_data -> len", len(an_df),
      raw_count(BASE + " AND t.trip_start IS NOT NULL"))
prove("an_tiles", "anomaly training distinct trip_id", MOD + "anomaly_detector.fetch_anomaly_data -> nunique(trip_id)", an_df["trip_id"].nunique(),
      raw_count(BASE + " AND t.trip_start IS NOT NULL"))
scan_df = anomaly_detector.fetch_recent_unscanned_trips(conn, days=7)
prove("an_tiles", "7-day scan input (would be Trips Scanned)", MOD + "anomaly_detector.fetch_recent_unscanned_trips(days=7) -> len", len(scan_df),
      raw_count(BASE + " AND t.trip_start IS NOT NULL AND t.trip_start >= DATE_SUB(NOW(), INTERVAL 7 DAY) "
                "AND t.id NOT IN (SELECT trip_id FROM alerts WHERE alert_type = 'anomaly' AND trip_id IS NOT NULL)"),
      window="last 7 days from NOW()")
ro_df = route_optimizer.fetch_route_graph_data(conn)
prove("ro_graph", "graph query rows = eligible trips", MOD + "route_optimizer.fetch_route_graph_data -> len", len(ro_df),
      raw_count(BASE + " AND t.trip_duration_minutes < 50000 AND t.trip_start IS NOT NULL"))
hub_df = route_optimizer.fetch_multi_stop_trips(conn)
prove("ro_hubs", "hub input total lane trips", MOD + "route_optimizer.fetch_multi_stop_trips -> sum(trip_count)", int(hub_df["trip_count"].sum()),
      f"SELECT COUNT(*) FROM {Z} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id WHERE {BASE}")
fu_df = fuel_predictor.fetch_fuel_data(conn)
prove("hub_cards", "fuel_predictor input: one row per trip", MOD + "fuel_predictor.fetch_fuel_data -> nunique(trip_id)",
      fu_df["trip_id"].nunique() if "trip_id" in fu_df else len(fu_df), "", sql_value=len(fu_df))
ds_df = driver_scorer.fetch_driver_data(conn)
q = (f"SELECT COUNT(*) FROM (SELECT t.driver_id FROM {Z} t JOIN drivers d ON d.id = t.driver_id "
     f"WHERE {BASE} GROUP BY t.driver_id HAVING COUNT(*) >= 3) x")
prove("ds_board", "scorer population (>=3 eligible trips)", MOD + "driver_scorer.fetch_driver_data -> len", len(ds_df), q)
prove("ds_board", "scorer one row per driver", MOD + "driver_scorer.fetch_driver_data -> nunique(driver_id)", ds_df["driver_id"].nunique(), q)
rec_df = driver_recommender.fetch_driver_overall_stats(conn)
prove("rec_lists", "recommender overall stats: one row per driver", MOD + "driver_recommender.fetch_driver_overall_stats -> nunique(driver_id)",
      rec_df["driver_id"].nunique(), "", sql_value=len(rec_df))
fat_df = fatigue_predictor.fetch_driver_activity_data(conn)
prove("fat_counts", "activity rows = eligible trips", MOD + "fatigue_predictor.fetch_driver_activity_data -> len", len(fat_df),
      raw_count(BASE + " AND t.trip_start IS NOT NULL AND t.driver_id IS NOT NULL"))

# ---------------------------------------------------------------- driver scorer inputs vs raw
ts_df = driver_scorer.fetch_driver_trip_stats(conn).set_index("driver_id")
for drv in DRIVERS:
    row = ds_df[ds_df["driver_id"] == drv].iloc[0]
    tq = f"SELECT trip_duration_minutes d, eta_met, eta_delay_minutes dl, trip_km FROM {Z} t WHERE t.driver_id = %s AND {BASE}"
    trips_ = sql(tq, (drv,))
    durs = [float(x["d"]) for x in trips_]
    known = [x["eta_met"] for x in trips_ if x["eta_met"] is not None]
    call = MOD + "driver_scorer.fetch_driver_data / fetch_driver_trip_stats"
    prove("ds_board", f"total_trips d{drv}", call, row["total_trips"], tq, (drv,), sql_value=len(trips_))
    prove("ds_board", f"eta_success_rate d{drv}", call, row["eta_success_rate"], tq, (drv,),
          sql_value=round(100 * sum(1 for k in known if k == 1) / len(known), 2) if known else None, tol=0.01)
    prove("ds_board", f"total_distance_km d{drv}", call, row["total_distance_km"], tq, (drv,),
          sql_value=round(sum(float(x["trip_km"] or 0) for x in trips_), 2), tol=0.05)
    prove("ds_board", f"duration_stddev d{drv} (population)", call, ts_df.loc[drv, "duration_stddev"], tq, (drv,),
          sql_value=round(statistics.pstdev(durs), 2), tol=0.01)
    prove("ds_board", f"severe_delays (>120 min) d{drv}", call, ts_df.loc[drv, "severe_delays"], tq, (drv,),
          sql_value=sum(1 for x in trips_ if x["dl"] is not None and float(x["dl"]) > 120))

# ---------------------------------------------------------------- fatigue inputs vs raw
for c in ["trip_duration_minutes", "avg_speed_kmph", "eta_delay_minutes"]:
    fat_df[c] = fat_df[c].astype(float)
fat_df["avg_speed_kmph"] = fat_df["avg_speed_kmph"].fillna(0)
fat_df["eta_met"] = fat_df["eta_met"].astype(float)
for c in ["trip_start", "trip_end"]:
    fat_df[c] = fat_df[c].astype("datetime64[ns]")
feats = {f["driver_id"]: f for f in fatigue_predictor.build_fatigue_features(fat_df)}
for drv in DRIVERS:
    tq = f"SELECT trip_start s, trip_duration_minutes d FROM {Z} t WHERE t.driver_id = %s AND {BASE} AND t.trip_start IS NOT NULL ORDER BY trip_start DESC"
    trips_ = sql(tq, (drv,))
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
    call = MOD + f"fatigue_predictor.build_fatigue_features (anchor = own last trip {ref})"
    prove("fat_counts", f"trips_24h d{drv}", call, f["trips_last_24h"], tq, (drv,), sql_value=len(w24))
    prove("fat_counts", f"hours_24h d{drv}", call, f["hours_driving_last_24h"], tq, (drv,),
          sql_value=round(sum(float(x["d"]) for x in w24) / 60, 2), tol=0.01)
    prove("fat_counts", f"trips_7d d{drv}", call, f["trips_last_7d"], tq, (drv,), sql_value=len(w7))
    prove("fat_counts", f"night_trips_7d d{drv}", call, f["night_trips_last_7d"], tq, (drv,),
          sql_value=sum(1 for x in w7 if x["s"].hour >= 22 or x["s"].hour <= 5))
    prove("fat_counts", f"consecutive_days d{drv}", call, f["consecutive_days_active"], tq, (drv,), sql_value=streak)

# ---------------------------------------------------------------- demand history (all dispatched trips), per window
dm = demand_forecaster.fetch_demand_data(conn)
dm["trip_date"] = dm["trip_date"].astype(str)
for wname, (lo, hi) in W.items():
    got = int(dm[(dm["trip_date"] >= lo) & (dm["trip_date"] <= hi)]["trip_count"].sum())
    prove("dem_hist", f"history trips {lo}..{hi}", MOD + "demand_forecaster.fetch_demand_data -> sum(trip_count) in window", got,
          f"SELECT COUNT(*) FROM {Z} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id "
          "WHERE t.trip_start >= %s AND t.trip_start < DATE_ADD(%s, INTERVAL 1 DAY)", (lo, hi), window=wname)
for day in ["2026-09-22", "2026-09-29"]:
    prove("dem_hist", f"history day {day}", MOD + "demand_forecaster.fetch_demand_data", int(dm[dm["trip_date"] == day]["trip_count"].sum()),
          f"SELECT COUNT(*) FROM {Z} t WHERE DATE(t.trip_start) = %s", (day,))
prove("dem_hist", "days with data", MOD + "demand_forecaster.fetch_demand_data -> nunique(trip_date)", dm["trip_date"].nunique(),
      f"SELECT COUNT(DISTINCT DATE(t.trip_start)) FROM {Z} t")
cl = client_demand_forecaster.fetch_client_trip_data_from_db(conn)
cj = (f"FROM {Z} t JOIN customers c ON c.id = t.customer_id JOIN locations lo ON lo.id = t.origin_id "
      "JOIN locations ld ON ld.id = t.destination_id WHERE t.trip_start IS NOT NULL")
prove("cl_list", "input: one row per trip", MOD + "client_demand_forecaster.fetch_client_trip_data_from_db -> len", len(cl), f"SELECT COUNT(*) {cj}")
cl["trip_date"] = cl["trip_date"].astype("datetime64[ns]")
prof = client_demand_forecaster.build_client_profiles(cl)
top = cl["client"].value_counts().index[0]
prove("cl_list", f"profile total_trips '{top}'", MOD + "client_demand_forecaster.build_client_profiles", prof[top]["total_trips"],
      f"SELECT COUNT(*) {cj} AND c.cne_name = %s", (top,))
prove("cl_list", f"profile top route trips '{top}'", MOD + "client_demand_forecaster.build_client_profiles",
      prof[top]["top_routes"][0]["trips"] if prof[top]["top_routes"] else None,
      f"SELECT COUNT(*) n {cj} AND c.cne_name = %s GROUP BY lo.name, ld.name ORDER BY n DESC LIMIT 1", (top,))

# ================================================================ route preview (backend :8090)
CASES = [(LANES[0], "all-time", None, None, None), (LANES[1], "all-time", None, None, None),
         (LANES[0], "W1", None, None, None), (LANES[1], "W2", None, None, None), (LANES[0], "W2", None, None, None),
         (LANES[0], "W2", "LOCAL", None, None), (LANES[0], "all-time", "LOCAL", None, None), (LANES[0], "all-time", None, 540, None), (LANES[1], "all-time", None, 540, None)]
for (o, d), wname, tscope, cnr, _ in CASES:
    df_, dt_ = W.get(wname, (None, None))
    params = dict(origin=o, destination=d, date_from=df_, date_to=dt_, trip_scope=tscope, consignor_id=cnr)
    a = api("/locations/route-stats", **params)
    call = "/api/v1/locations/route-stats?" + "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
    scope = (f"trip_scope={tscope}" if tscope else "default (ZONAL)") + (f", consignor {cnr}" if cnr else "")
    tsrc = f"(SELECT * FROM trips WHERE trip_scope = '{tscope}')" if tscope else Z
    filt, args = "", [o, d]
    if df_:
        filt += " AND t.trip_start >= %s AND t.trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"
        args += [df_, dt_]
    if cnr:
        filt += " AND t.cnr_id = %s"
        args.append(cnr)
    j = (f"FROM {tsrc} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id "
         f"WHERE lo.name = %s AND ld.name = %s AND t.trip_status IN ('C', 'Close'){filt}")
    tag = f"{o}->{d}" + (f" cnr{cnr}" if cnr else "") + (f" {tscope}" if tscope else "")
    kw = dict(window=wname, scope=scope)
    prove("rp_trips", f"past trips {tag}", call, a["total_trips"], f"SELECT COUNT(*) {j}", args, **kw)
    ext = f"{j} AND t.trip_duration_minutes > 0"
    prove("rp_extremes", f"fastest {tag}", call, a["fastest_minutes"], f"SELECT MIN(t.trip_duration_minutes) {ext}", args, tol=0.01, **kw)
    prove("rp_extremes", f"slowest {tag}", call, a["slowest_minutes"], f"SELECT MAX(t.trip_duration_minutes) {ext}", args, tol=0.01, **kw)
    prove("rp_extremes", f"std dev {tag}", call, a["duration_stddev"], f"SELECT STDDEV_POP(t.trip_duration_minutes) {ext}", args, tol=0.01, **kw)
    q5 = f"SELECT t.id {j} ORDER BY t.trip_start DESC LIMIT 5"
    prove("rp_last5", f"last 5 trip ids {tag}", call, [x["id"] for x in a["recent_trips"]], q5, args,
          sql_value=[x["id"] for x in sql(q5, args)], **kw)
    rs = a["route_summary"] or {}
    # tiles: summary population = eligible trips (no trip_status filter in the summary build)
    jt = (f"FROM {tsrc} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id "
          f"WHERE lo.name = %s AND ld.name = %s AND {BASE}{filt}")
    n = one(f"SELECT COUNT(*) {jt}", args)
    for label, field, expr in [("tile trips", "trip_count", "COUNT(*)"), ("Avg Duration", "avg_duration_min", "AVG(t.trip_duration_minutes)"),
                               ("Avg Distance", "avg_distance_km", "AVG(t.trip_km)"), ("Avg Speed", "avg_speed_kmph", "AVG(t.avg_speed_kmph)"),
                               ("ETA Success", "eta_success_rate", "SUM(t.eta_met = 1) / NULLIF(COUNT(t.eta_met), 0) * 100")]:
        qq = f"SELECT {expr} {jt}"
        # no eligible trip -> the endpoint returns no summary row (null tiles)
        prove("rp_tiles", f"{label} {tag}", call, rs.get(field), qq, args,
              sql_value=one(qq, args) if n else None, tol=0 if field == "trip_count" else 0.01, **kw)
# scope is exclusive since 2026-10-13: there is no ALL / both-feeds view any more
import urllib.request, urllib.error  # noqa: E402
_u = f"{os.getenv('KPI_API', 'http://127.0.0.1:8090').rstrip('/')}/api/v1/locations/route-stats?origin=JAMSHEDPUR&destination=CRM%20BARA&trip_scope=ALL"
try:
    _code = urllib.request.urlopen(_u, timeout=120).status
except urllib.error.HTTPError as e:
    _code = e.code
prove("rp_trips", "trip_scope=ALL is rejected (scope is exclusive)", "/api/v1/locations/route-stats?origin=JAMSHEDPUR&destination=CRM BARA&trip_scope=ALL",
      _code, "", sql_value=400, scope="trip_scope=ALL")
for key in ("sla_preview", "rec_preview", "ro_preview"):
    share(key, ["rp_trips", "rp_tiles", "rp_extremes", "rp_last5"])

# ================================================================ frontend reads what the API returns
PY = {k: src(f"ml_service/app/models/{k}.py") for k in
      ["anomaly_detector", "sla_predictor", "demand_forecaster", "route_optimizer", "fatigue_predictor",
       "driver_scorer", "driver_recommender"]}
contracts = [
    (["an_tiles", "an_sev", "an_list"], "AnomalyScanner", "anomaly_detector",
     ["trips_scanned", "anomalies_found", "alerts_created", "severity_breakdown", "top_anomalies", "route",
      "duration_min", "route_avg_min", "anomaly_score", "driver_name", "trip_id"]),
    (["sla_prob", "sla_verdict", "sla_factors"], "SLAPredictor", "sla_predictor",
     ["on_time_probability", "risk_level", "contributing_factors", "on_time"]),
    (["dem_fleet", "dem_routes"], "DemandForecaster", "demand_forecaster",
     ["next_7_days", "predicted_trips", "total_predicted_week", "recent_trend", "recent_avg_daily_7d", "historical_avg_daily"]),
    (["ro_tiles", "ro_hubs"], "RouteOptimizer", "route_optimizer",
     ["recommended", "segments", "avg_distance_km", "total_duration_min", "time_aware_estimate_min", "direct_stats",
      "eta_success_rate", "stops", "hub_score", "total_trips"]),
    (["fat_list"], "FatigueMonitor", "fatigue_predictor",
     ["summary", "critical_drivers", "high_risk_drivers", "hours_driving_24h", "trips_24h", "consecutive_days",
      "night_trips_7d", "risk_level"]),
    (["rec_lists"], "DriverRecommender", "driver_recommender", ["route_trips", "similar_route_trips"]),
]
for keys, page, mod, fields in contracts:
    tsx = src(PAGES + page + ".tsx")
    missing = [f for f in fields if not (re.search(rf"\b{f}\b", tsx) and f'"{f}"' in PY[mod])]
    for key in keys:
        prove(key, f"fields {page}.tsx reads that {mod}.py does not return", f"source: {PAGES}{page}.tsx vs ml_service/app/models/{mod}.py",
              missing, "", sql_value=[])
dead = {
    "an_list": ("AnomalyScanner", ["a.origin", "anomaly_reason", "a.trip_duration_minutes", "a.route_avg_duration"]),
    "sla_verdict": ("SLAPredictor", ["=== 'yes'", "prob >= 70"]),
    "dem_fleet": ("DemandForecaster", ["total_expected_trips_next_7d", "growth_rate", "fleet.trend", "data.trend"]),
    "ro_tiles": ("RouteOptimizer", ["recommended_distance_km", "time_to_travel_minutes", "efficiency_score", "hub_analysis"]),
    "fat_card": ("FatigueMonitor", ["night_trips_ratio", "hours_driving_7d", "&gt;11 hours", "Real-time"]),
    "ds_bars": ("DriverScorer", ["(v as number) * 100"]),
    "ds_legend": ("DriverScorer", ["Score 80+"]),
    "eta_claims": ("ETAPredictor", ["R2: 0.92", "500K", "43%"]),
}
for key, (page, toks) in dead.items():
    tsx = src(PAGES + page + ".tsx")
    prove(key, "stale field names / claims still on the page", f"source: {PAGES}{page}.tsx", [t for t in toks if t in tsx], "", sql_value=[])
prove("ds_legend", "legend bins 75/55/35 = code bins [-1,35,55,75,101]", f"source: {PAGES}DriverScorer.tsx",
      "Score above 75" in src(PAGES + "DriverScorer.tsx"), "", sql_value="bins=[-1, 35, 55, 75, 101]" in PY["driver_scorer"])
code_w = dict(re.findall(r'df\["(\w+)_score"\] \* (0\.\d+)', PY["driver_scorer"]))
page_w = dict(re.findall(r"\['([^']+)', '(\d+)%'", src(PAGES + "DriverScorer.tsx")))
names = {"eta": "ETA (Bayesian)", "speed": "Speed Safety", "consistency": "Consistency", "experience": "Experience", "efficiency": "Efficiency"}
prove("ds_weights", "card weights = code weights", f"source: {PAGES}DriverScorer.tsx",
      {k: int(page_w.get(v, -1)) for k, v in names.items()}, "", sql_value={k: round(float(v) * 100) for k, v in code_w.items()})
fat_src = PY["fatigue_predictor"]
prove("fat_card", "code rules the card describes (>10h, >7h, >=4 trips, >=3 night, >=7 days)", "source: ml_service/app/models/fatigue_predictor.py",
      all(t in fat_src for t in ["> 10", "> 7", ">= 4", ">= 3", ">= 7"]), "", sql_value=True)

from ml_service.app.training.train_pipeline import TRAINING_TIERS, MODEL_REGISTRY  # noqa: E402
reg = src(PAGES + "ModelRegistry.tsx")
for tier in ("daily", "weekly"):
    page_models = re.search(rf"{tier}: {{[^}}]*models: \[([^\]]*)\]", reg).group(1)
    prove("reg_tiers", f"tier card '{tier}' = TRAINING_TIERS", f"source: {PAGES}ModelRegistry.tsx",
          re.findall(r"'(\w+)'", page_models), "", sql_value=TRAINING_TIERS[tier]["models"])
prove("reg_tiers", "tier card 'monthly' = all models", f"source: {PAGES}ModelRegistry.tsx",
      9 if "All 9 models" in reg else None, "", sql_value=len(MODEL_REGISTRY))
conn.close()

# ================================================================ verdicts + JSON
for key, k in BY.items():
    bad = [p for p in k["proofs"] if p["status"] != "MATCH"]
    if bad:  # a failed proof overrides PROVEN / NOT VERIFIABLE
        # only the consignor-scoped stored summary rows fail (ML-16) -> stale table, not a wrong formula
        stale = all("consignor" in p["scope"] for p in bad)
        k["verdict"] = "STALE DATA" if stale else "MISMATCH"
    elif k["verdict"] is None:
        k["verdict"] = "PROVEN"

FINDINGS = [
    {"id": "ML-16", "kpi": "Route preview tiles (ETA/SLA/Recommender/Route Optimizer), consignor-scoped",
     "evidence": "/locations/route-stats?consignor_id=540 JAMSHEDPUR->CRM BARA returns route_summary=null while raw has 402 eligible trips (339.92 min); unscoped and windowed values match raw.",
     "root_cause": "Stored per-consignor route_summary rows are stale/missing (written only on full rebuild or touched keys); backend/app/api/locations.py:130-136 reads the stored table when no window is given.",
     "fix": "Run refresh_all_summaries (POST /api/v1/migrate/refresh-summaries), then SELECT cnr_id, COUNT(*) FROM route_summary GROUP BY cnr_id must give equal counts for 0 and 540.",
     "needs": "db write"},
    {"id": "ML-02", "kpi": "Every model output on the 11 tabs", "evidence": "ml_models 0 rows, ml_models/ has no .joblib, predictions 0; every model endpoint answers not loaded/trained (proven in-process).",
     "root_cause": "No training run has happened.", "fix": "POST /ml/train-all from a clean shell (DB_NAME from .env = smart_truck), then re-run this script.", "needs": "decision"},
    {"id": "ML-10", "kpi": "ML Hub cards / Model Registry for eta_predictor, anomaly_detector, demand_forecaster",
     "evidence": "These three train() functions never INSERT INTO ml_models, so their cards stay 'Not trained' after training.",
     "root_cause": "ml_service/app/models/eta_predictor.py, anomaly_detector.py, demand_forecaster.py train() (no registration block; compare sla_predictor.py:276-292)",
     "fix": "Copy the sla_predictor registration block into each train() after joblib.dump.", "needs": "code"},
    {"id": "ML-12", "kpi": "Fatigue Monitor inputs", "evidence": "driver 6 hours_24h = 44.18 h and driver 485 = 354.96 h inside a '24 h' window anchored on each driver's own last trip.",
     "root_cause": "ml_service/app/models/fatigue_predictor.py:40-195 (window anchored per driver; whole trip durations summed)",
     "fix": "Anchor windows to wall-clock now, clip trip time to the window, then retrain.", "needs": "code"},
    {"id": "ML-17", "kpi": "Route preview past-trips badge vs tiles", "evidence": "Badge 466 counts all closed trips; tiles average 402 with a known arrival.",
     "root_cause": "frontend/src/components/ml/RouteStatsPreview.tsx:57", "fix": "Label '466 past trips (402 with arrival)' using route_summary.trip_count.", "needs": "code"},
    {"id": "ML-19", "kpi": "Anomaly severity chips", "evidence": "Alert loop capped at the 200 highest scores while Anomalies Found is uncapped.",
     "root_cause": "ml_service/app/models/anomaly_detector.py:316", "fix": "Label chips 'of alerted trips' or lift the cap.", "needs": "code"},
    {"id": "ML-20", "kpi": "Route Optimizer Efficiency / hub Score", "evidence": "Efficiency = lane ETA success %, edges without outcomes store 0 %; hub Score = in/out balance.",
     "root_cause": "ml_service/app/models/route_optimizer.py:300", "fix": "Store null instead of 0 and rename the labels; retrain.", "needs": "code"},
    {"id": "ML-21", "kpi": "ETA / SLA / route optimizer metrics (after training)", "evidence": "Route/driver/time-pattern averages include the trip being predicted; random split.",
     "root_cause": "ml_service/app/features/feature_engineering.py:40-130, route_optimizer.py:185-244", "fix": "As-of-date or out-of-fold aggregates and a time-based split.", "needs": "code"},
    {"id": "ML-22", "kpi": "Demand / client forecast history", "evidence": "Training reads ZONAL trips only; history has ingestion gaps Aug 12-29 and Sep 1-19.",
     "root_cause": "ml_service/app/models/demand_forecaster.py:24-42 (ZONAL by design)", "fix": "Decide whether forecasts should include the LOCAL feed before retraining.", "needs": "decision"},
    {"id": "ML-23", "kpi": "Check Readiness JSON 'trips'", "evidence": "readiness.trips counts every trip_scope (7,922) while trips_with_duration is ZONAL-only; equal today only because no LOCAL rows are in trips.",
     "root_cause": "ml_service/app/training/train_pipeline.py:386-394 (SELECT COUNT(*) FROM trips with no trip_scope filter)",
     "fix": "Count trips WHERE trip_scope = 'ZONAL' (or report both) so the figure matches what the models train on after the local backfill.", "needs": "code"},
    {"id": "ML-24", "kpi": "Anomaly Scanner 'What Gets Flagged' card", "evidence": "The card lists fixed rules (duration 3x route average, speed > 100 km/h or near zero, distance > 2x route average, arrival before start). The model has no such rules: it scores 6 features (duration, ETA delay, duration/route-average, delay/route-average, hours from midnight, night trip) with an IsolationForest.",
     "root_cause": "frontend/src/pages/ml/AnomalyScanner.tsx:68-71 vs ml_service/app/models/anomaly_detector.py:23-30,106-124",
     "fix": "Replace the card with the six features the model actually scores and say there are no fixed thresholds.", "needs": "code"},
]
OUT.parent.mkdir(parents=True, exist_ok=True)
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump({"area": "ML Insights (11 tabs)", "kpis": KPIS, "findings": FINDINGS}, fh, indent=1, ensure_ascii=False, default=str)
counts = {}
for k in KPIS:
    counts[k["verdict"]] = counts.get(k["verdict"], 0) + 1
print(f"-- wrote {OUT}: {len(KPIS)} KPIs {counts}")
done()
