"""Customer handbook for ML Insights (area 08). Read-only.

Every example number comes from a SELECT run here (stored next to it), every
:8090 example is read back from the API, and ML-service values (not served on
:8090) are read in-process and recorded in api_note with api_call = null.
Writes kpi_audit3/handbook/08_ml.json, joined on the proof JSON's menu/tab/kpi.
"""
import json
import os
import re
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, one  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT.parent / "kpi_audit3"
PROOF = json.load(open(AUDIT / "08_ml.json", encoding="utf-8"))
LINEAGE = {(r["table"], r["column"]): r for r in json.load(open(AUDIT / "lineage.json", encoding="utf-8"))}

Z = "(SELECT * FROM trips WHERE trip_scope = 'ZONAL')"
ZL = "(SELECT * FROM trips WHERE trip_scope = 'LOCAL')"
BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
        "AND t.trip_duration_minutes > 0")
LANE = (f"FROM {Z} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id "
        "WHERE lo.name = 'JAMSHEDPUR' AND ld.name = 'KANPUR'")
DAY = " AND t.trip_start >= '2026-09-25' AND t.trip_start < DATE_ADD('2026-09-25', INTERVAL 1 DAY)"
TRIPZ = f"FROM {Z} t WHERE t.dispatch_entry_no = '30054641'"
RS = "/locations/route-stats?origin=JAMSHEDPUR&destination=KANPUR&date_from=2026-09-25&date_to=2026-09-25"


def fmt(v, dec=None):
    if v is None:
        return "null"
    if isinstance(v, (Decimal, float)) or dec is not None:
        return f"{float(v):.{dec if dec is not None else 2}f}"
    return str(v)


def inp(label, q, dec=None):
    q = " ".join(q.split())
    return [label, fmt(one(q), dec), q]


def path_get(obj, path):
    for part in path.replace("]", "").replace("[", ".").split("."):
        obj = obj[int(part)] if part.isdigit() else obj[part]
    return obj


def ex(sample, inputs, working, result, api_call=None, api_field=None, screen=None, api_note=None, dec=None):
    """screen is read from :8090 when api_call is given; otherwise it is the
    in-process ML value passed in (api_note says how it was obtained)."""
    if api_call:
        screen = fmt(path_get(api(api_call.split("?")[0], **dict(
            kv.split("=") for kv in api_call.split("?")[1].split("&"))), api_field), dec)
    e = {"sample": sample, "inputs": inputs, "working": working, "result": result, "screen": screen,
         "api_call": api_call, "api_field": api_field}
    if api_note:
        e["api_note"] = api_note
    if result != screen:
        e["status"] = "MISMATCH"
    return e


def F(table, column, label, meaning):
    r = LINEAGE.get((table, column))
    if r is None:
        raise KeyError((table, column))
    f = {"label": label, "table": table, "column": column, "zonal_key": r.get("zonal_key"),
         "local_key": r.get("local_key"), "meaning": meaning}
    if r.get("from"):
        f["from"] = r["from"]
    return f


def D(label, how, meaning):
    return {"label": label, "table": None, "column": None, "zonal_key": None, "local_key": None,
            "derived": how, "meaning": meaning}


def T(col, label, meaning, src=None):
    """A trips column plus the stored provider column it is built from."""
    out = [F("trips", col, label, meaning)]
    if src:
        out.append(F(*src, label + " (provider value)", meaning))
    return out


FL = {
    "start": T("trip_start", "Departure time", "when the truck left", ("tta_trips", "dt_trip_start")),
    "arr": T("trip_end", "Arrival time", "when the truck reached the destination", ("tta_trips", "dt_trip_ata")),
    "eta": [F("tta_trips", "dt_trip_eta", "Promised arrival (ETA)", "the arrival time promised at dispatch")],
    "dur": T("trip_duration_minutes", "Trip duration (minutes)", "departure to arrival, door to door"),
    "km": T("trip_km", "Distance travelled (km)", "GPS distance of the trip", ("tta_trip_metrics", "d_distance_travelled_km")),
    "speed": T("avg_speed_kmph", "Average speed (km/h)", "distance divided by door-to-door hours"),
    "met": T("eta_met", "On time (1/0)", "1 if it arrived by the promised time, 0 if later, empty if unknown"),
    "delay": T("eta_delay_minutes", "Delay (minutes)", "minutes after the promised time, 0 if on time"),
    "eds": T("eta_data_status", "Arrival known", "'available' when an arrival time exists"),
    "status": T("trip_status", "Trip status", "Close / C for a closed trip", ("tta_trips", "c_trip_status")),
    "org": T("origin_id", "Origin", "dispatch plant", ("tta_trips", "s_org_node_name")),
    "dest": T("destination_id", "Destination", "delivery place", ("tta_trips", "s_dest_node_name")),
    "drv": T("driver_id", "Driver", "driver of the trip", ("tta_trips", "s_driver_name")),
    "veh": T("vehicle_id", "Vehicle", "truck number", ("tta_trips", "s_asset_id")),
    "cne": T("customer_id", "Consignee (client)", "who receives the goods", ("tta_trips", "s_cne_name")),
    "scope": T("trip_scope", "Feed (ZONAL / LOCAL)", "which provider report the trip came from", ("tta_trips", "s_trip_scope")),
    "trip_no": T("dispatch_entry_no", "Trip number", "provider trip number", ("tta_trips", "i_trip_no")),
}
RSUM = D("Lane summary (route_summary)", "one row per lane built from eligible zonal trips: COUNT, AVG duration/km/speed, on-time % (backend/app/services/data_migration.py:695-704, filter :673-674)",
         "pre-computed lane averages")
DSUM = D("Driver summary (driver_summary)", "one row per driver built from eligible zonal trips (backend/app/services/data_migration.py:676-692)", "pre-computed driver averages")
VSUM = D("Vehicle summary (vehicle_summary)", "one row per vehicle built from eligible zonal trips (backend/app/services/data_migration.py:706-716)", "pre-computed vehicle averages")
MLM = D("Model registry (ml_models)", "one row per trained model version, written by training (e.g. ml_service/app/models/sla_predictor.py:276-292)", "which models exist and are active")

NOTRAINED = "No model is trained yet (the model registry has no row for it and there is no model file), so the page shows a 'not trained' message instead of a prediction."
ML = "in-process TestClient(ml_service.app.main.app) "
R_ELIG = "Only zonal trips with a known arrival and a positive duration are used (ml_service/app/models/eta_predictor.py:64-68)"
R_ZONAL = "Only ZONAL trips are read; local trips are not part of any ML model by design (ml_service/app/models/eta_predictor.py:58)"

# ---------------------------------------------------------------- in-process ML values
from fastapi.testclient import TestClient  # noqa: E402
from ml_service.app.main import app  # noqa: E402
from config.api_keys import authenticate  # noqa: E402
from config.database import get_connection  # noqa: E402
from config.settings import settings  # noqa: E402
assert not list(Path(settings.ML_MODELS_DIR).glob('*.joblib')), 'a model exists - anomaly scan would write alerts'
app.dependency_overrides[authenticate] = lambda: None
ml = TestClient(app)
models = ml.get("/ml/models").json()
ready = ml.get("/ml/training/readiness").json()
etaZ = ml.post("/ml/predict/eta", json={"origin": "JAMSHEDPUR", "destination": "KANPUR", "driver_id": 2993,
                                       "vehicle_id": 2503, "trip_start": "2026-09-25T21:31:50"}).json()
lane = {"origin": "JAMSHEDPUR", "destination": "KANPUR"}
r_sla = ml.post("/ml/predict/sla", json={**lane, "driver_id": 2993, "vehicle_id": 2503, "trip_start": "2026-09-25T21:31:50"})
r_fat = ml.get("/ml/drivers/fatigue")
r_rec = ml.post("/ml/recommend/drivers", json=lane)
r_fc = ml.get("/ml/forecast/trips")
r_dem = ml.get("/ml/forecast/demand")
r_opt = ml.post("/ml/optimize/route", json=lane)
r_hub = ml.get("/ml/optimize/hubs")
r_cl = ml.get("/ml/clients")
r_an = ml.post("/ml/scan/anomalies", params={"days": 7})  # safe: no model file (asserted above), so the scan writes nothing
r_clf = ml.get("/ml/clients/forecast")
scores = ml.get("/ml/drivers/scores", params={"limit": 200}).json()
conn = get_connection()
from ml_service.app.models import demand_forecaster, client_demand_forecaster, route_optimizer, fatigue_predictor, driver_scorer  # noqa: E402
dm = demand_forecaster.fetch_demand_data(conn)
dm["trip_date"] = dm["trip_date"].astype(str)
dm_day = int(dm[dm["trip_date"] == "2026-09-25"]["trip_count"].sum())
dm_lane = int(dm[(dm["trip_date"] == "2026-09-25") & (dm["destination"] == "KANPUR") & (dm["origin"] == "JAMSHEDPUR")]["trip_count"].sum())
cl = client_demand_forecaster.fetch_client_trip_data_from_db(conn)
cl["trip_date"] = cl["trip_date"].astype("datetime64[ns]")
prof = client_demand_forecaster.build_client_profiles(cl)
hub_df = route_optimizer.fetch_multi_stop_trips(conn)
hubs_jam_out = int(hub_df[hub_df["origin"] == "JAMSHEDPUR"]["trip_count"].sum())
ds_df = driver_scorer.fetch_driver_data(conn)


def msg(resp):
    b = resp.json()
    return f"HTTP {resp.status_code}: " + str((b.get("detail") or b.get("error")) if isinstance(b, dict) else b)


def nt(resp):
    """'not trained' when the endpoint honestly says so (404 detail or {error}), else the raw message."""
    m = msg(resp)
    return "not trained" if re.search(r"not (loaded|trained)", m, re.I) else m


def model_rows(name):
    return inp(f"Registered versions of {name}", f"SELECT COUNT(*) FROM ml_models WHERE model_name = '{name}'")


# Trip Z feature inputs, reused by several model KPIs
Z_IN = [
    inp("Trip Z actual duration (min)", f"SELECT t.trip_duration_minutes {TRIPZ}", 2),
    inp("Trip Z distance (km)", f"SELECT t.trip_km {TRIPZ}", 2),
    inp("Trip Z on time (1 = yes)", f"SELECT t.eta_met {TRIPZ}"),
    inp("Lane JAMSHEDPUR->KANPUR eligible zonal trips (all dates)", f"SELECT COUNT(*) {LANE} AND {BASE}"),
    inp("Lane average duration (min)", f"SELECT ROUND(AVG(t.trip_duration_minutes), 2) {LANE} AND {BASE}", 2),
    inp("Lane on-time % (arrival known)", f"SELECT ROUND(SUM(t.eta_met = 1) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) {LANE} AND {BASE}", 2),
    inp("Trips by Trip Z's driver (LALAN KUMAR YADAV, id 2993)", f"SELECT COUNT(*) FROM {Z} t WHERE t.driver_id = 2993 AND {BASE}"),
    inp("Trips by Trip Z's vehicle (id 2503)", f"SELECT COUNT(*) FROM {Z} t WHERE t.vehicle_id = 2503 AND {BASE}"),
]

H = {}
# ================================================================ ML Hub
H["hub_models"] = dict(
    plain="How many trained model versions the system holds. Zero means no machine-learning model has been trained yet, so no tab can show a prediction.",
    formula="Models = number of rows in the model registry table ml_models",
    steps=["1. Read every row of the model registry (ml_models).", "2. Count them; each training run adds one version row."],
    fields=[MLM],
    example=ex("Registry today", [inp("Rows in ml_models", "SELECT COUNT(*) FROM ml_models")], "count of rows", "0",
               screen=fmt(models["count"]), api_field="count", api_note=ML + "GET /ml/models"),
    rules=["Every stored version is counted, including older inactive ones (ml_service/app/serving/model_server.py:436-446)"],
    caveats=["After several trainings this counts versions, not distinct models."], unverified=[])
H["hub_active"] = dict(
    plain="How many model versions are switched on and answering predictions.",
    formula="Active = rows in ml_models with is_active = 1",
    steps=["1. Read the model registry.", "2. Count rows marked active."], fields=[MLM],
    example=ex("Registry today", [inp("Active rows in ml_models", "SELECT COUNT(*) FROM ml_models WHERE is_active = 1")], "count of rows", "0",
               screen=fmt(sum(1 for m in models["models"] if m["is_active"])), api_field="models[is_active=1].length",
               api_note=ML + "GET /ml/models, counting models with is_active = 1 (MLHub.tsx:117)"),
    rules=["A model serves only its active version (ml_service/app/serving/model_server.py:41)"], caveats=[], unverified=[])
H["hub_cards"] = dict(
    plain="One card per model showing its version and headline accuracy once trained, or 'Not trained'. Today every card truthfully says 'Not trained'.",
    formula="Card = first ml_models row whose model_name equals the card's model; none -> 'Not trained'",
    steps=["1. Read the registry.", "2. For each of the 9 models look for a row with its name.", "3. No row -> the card shows 'Not trained' (frontend/src/pages/ml/MLHub.tsx:157)."],
    fields=[MLM],
    example=ex("Registry today", [inp("Distinct model names registered", "SELECT COUNT(DISTINCT model_name) FROM ml_models")], "count of names", "0",
               screen=fmt(len({m["model_name"] for m in models["models"]})), api_field="models[].model_name (distinct)", api_note=ML + "GET /ml/models"),
    rules=["The ETA, anomaly and demand models do not write a registry row when trained, so their cards would stay 'Not trained' even after training (ml_service/app/models/sla_predictor.py:276-292 has the registration step; eta_predictor.py, anomaly_detector.py and demand_forecaster.py have none)"],
    caveats=["Finding ML-10: three cards cannot turn green until their training code registers them."], unverified=[])

# ================================================================ route preview (served on :8090)
rp_in = [
    inp("Closed zonal trips on JAMSHEDPUR->KANPUR departing 25 Sep", f"SELECT COUNT(*) {LANE} AND t.trip_status IN ('C', 'Close'){DAY}"),
    inp("of which with a known arrival (used by the tiles)", f"SELECT COUNT(*) {LANE} AND {BASE}{DAY}"),
    inp("Trip Z status", f"SELECT t.trip_status {TRIPZ}"),
]
H["rp_trips"] = dict(
    plain="How many closed trips have run on the lane you picked. It tells you how much history the averages and the model can lean on.",
    formula="Past trips = COUNT of zonal trips on origin -> destination with trip_status 'C' or 'Close' (departure date in the window, if one is given)",
    steps=["1. Take zonal trips whose origin and destination names match the lane.", "2. Keep closed trips (status C / Close).",
           "3. If a date window is given, keep trips that departed in it (end day included).", "4. Count them."],
    fields=FL["org"] + FL["dest"] + FL["status"] + FL["start"] + FL["scope"],
    example=ex("ZONAL 2026-09-25, lane of Trip Z", rp_in, "count of closed trips", rp_in[0][1], api_call=RS, api_field="total_trips"),
    rules=["Only closed trips count (backend/app/api/locations.py:162)", "The date filter uses the departure time, end day inclusive (backend/app/core/sql.py:13-28)",
           "Feed is ZONAL unless LOCAL is asked for; ALL or both feeds is refused (backend/app/core/sql.py:57-63,73-75)"],
    caveats=["The ML pages do not send a date window, so the screen shows all-time zonal history for the lane.",
             "This badge counts every closed trip; the tiles next to it average only trips with a known arrival, so the two counts can differ (finding ML-17)."],
    unverified=[])
loc_in = [inp("Local trips on JAMSHEDPUR->CRM BARA in the provider table (tta_trips) departing 10 Sep",
              "SELECT COUNT(*) FROM tta_trips WHERE s_trip_scope = 'LOCAL' AND s_org_node_name = 'JAMSHEDPUR' AND s_dest_node_name = 'CRM BARA' AND dt_trip_start >= '2026-09-10' AND dt_trip_start < '2026-09-11'"),
          inp("Local trips in the trips table (any date)", f"SELECT COUNT(*) FROM {ZL} t"),
          inp("Trip L (776712) in the trips table", "SELECT COUNT(*) FROM trips WHERE dispatch_entry_no = '776712'")]
H["rp_trips"]["example_local"] = ex("LOCAL 2026-09-10, lane of Trip L", loc_in, "count of closed local trips in trips", loc_in[1][1],
                                    api_call="/locations/route-stats?origin=JAMSHEDPUR&destination=CRM BARA&date_from=2026-09-10&date_to=2026-09-10&trip_scope=LOCAL",
                                    api_field="total_trips")
H["rp_trips"]["caveats"].append("Local trips are in the provider table but not yet loaded into the trips table, so the LOCAL view of this badge is 0 (see example_local).")

t_in = [inp("Eligible zonal trips on the lane departing 25 Sep", f"SELECT COUNT(*) {LANE} AND {BASE}{DAY}"),
        inp("Sum of their durations (min)", f"SELECT SUM(t.trip_duration_minutes) {LANE} AND {BASE}{DAY}", 2),
        inp("Trip Z duration (min)", f"SELECT t.trip_duration_minutes {TRIPZ}", 2),
        inp("Average duration (min)", f"SELECT ROUND(AVG(t.trip_duration_minutes), 2) {LANE} AND {BASE}{DAY}", 2)]
H["rp_tiles"] = dict(
    plain="Typical door-to-door time, distance, speed and on-time rate on the lane. These are the historical yardsticks a prediction is compared with.",
    formula="Avg Duration = SUM(trip_duration_minutes) ÷ eligible trips; Avg Distance = AVG(trip_km); Avg Speed = AVG(avg_speed_kmph); ETA Success = trips with eta_met = 1 ÷ trips with eta_met known × 100",
    steps=["1. Take zonal trips on the lane with a known arrival and a positive duration.", "2. Average their duration, distance and speed.",
           "3. On-time % = on-time trips ÷ trips whose on-time result is known × 100.", "4. Round to 2 decimals."],
    fields=FL["dur"] + FL["km"] + FL["speed"] + FL["met"] + FL["eds"] + FL["arr"] + [RSUM],
    example=ex("ZONAL 2026-09-25, lane of Trip Z", t_in, f"{t_in[1][1]} ÷ {t_in[0][1]}", t_in[3][1], api_call=RS, api_field="route_summary.avg_duration_min", dec=2),
    rules=["A trip without an arrival has no duration and is left out, not counted as 0 (backend/app/services/data_migration.py:673-674)",
           "Without a date window the stored lane summary is read; with a window it is rebuilt live from trips (backend/app/services/data_migration.py:753-765)",
           "Trips whose on-time result is unknown are left out of the on-time % (backend/app/services/data_migration.py:700)"],
    caveats=["Speed is the average of each trip's door-to-door speed, so it includes loading and waiting time.",
             "With a consignor selected and no window, the stored per-consignor lane summary can be missing and the tiles go blank (finding ML-16, needs a summary refresh)."],
    unverified=[])
e_in = [inp("Fastest eligible duration on the lane, 25 Sep (min)", f"SELECT MIN(t.trip_duration_minutes) {LANE} AND t.trip_status IN ('C', 'Close') AND t.trip_duration_minutes > 0{DAY}", 2),
        inp("Slowest (min)", f"SELECT MAX(t.trip_duration_minutes) {LANE} AND t.trip_status IN ('C', 'Close') AND t.trip_duration_minutes > 0{DAY}", 2),
        inp("Trips with a duration", f"SELECT COUNT(*) {LANE} AND t.trip_status IN ('C', 'Close') AND t.trip_duration_minutes > 0{DAY}")]
H["rp_extremes"] = dict(
    plain="The quickest and slowest trip on the lane and how spread out durations are. A wide spread means the average alone is a weak guide.",
    formula="Fastest = MIN(trip_duration_minutes); Slowest = MAX; Std Dev = population standard deviation, over closed trips with duration > 0",
    steps=["1. Take closed zonal trips on the lane with a positive duration.", "2. Take the smallest and largest duration.", "3. Compute the population standard deviation."],
    fields=FL["dur"] + FL["status"],
    example=ex("ZONAL 2026-09-25, lane of Trip Z", e_in, "minimum of the durations", e_in[0][1], api_call=RS, api_field="fastest_minutes", dec=2),
    rules=["Only closed trips with a positive duration (backend/app/api/locations.py:175-176)", "Standard deviation is the population form (MySQL STDDEV) (backend/app/api/locations.py:171)"],
    caveats=[], unverified=["Very small 'fastest' values on other lanes may be recording artefacts (arrival logged at dispatch); not proven trip by trip here."])
l_in = [inp("Most recent closed trip on the lane, 25 Sep (trip number)",
            f"SELECT t.dispatch_entry_no {LANE} AND t.trip_status IN ('C', 'Close'){DAY} ORDER BY t.trip_start DESC LIMIT 1"),
        inp("Its departure", f"SELECT CAST(t.trip_start AS CHAR) {TRIPZ}"),
        inp("Its on-time flag", f"SELECT t.eta_met {TRIPZ}")]
H["rp_last5"] = dict(
    plain="The five latest trips on the lane with driver, duration, speed and whether each arrived on time.",
    formula="Latest 5 closed zonal trips on the lane, newest departure first",
    steps=["1. Take closed zonal trips on the lane.", "2. Sort by departure, newest first.", "3. Show the first 5 with driver, duration, speed and On Time / Late / Unknown."],
    fields=FL["trip_no"] + FL["drv"] + FL["dur"] + FL["speed"] + FL["met"] + FL["start"],
    example=ex("ZONAL 2026-09-25, lane of Trip Z", l_in, "first row after sorting", l_in[0][1], api_call=RS, api_field="recent_trips[0].dispatch_entry_no"),
    rules=["Newest 5 by departure time (backend/app/api/locations.py:151)", "Empty on-time flag shows 'Unknown', not 'Late' (frontend/src/components/ml/RouteStatsPreview.tsx:102)"],
    caveats=[], unverified=[])

# ================================================================ ETA
H["eta_pred"] = dict(
    plain="Once trained, the ETA model estimates how many minutes a planned trip will take from lane, driver, vehicle and departure-time history. " + NOTRAINED,
    formula="Predicted duration = trained regression model applied to 22 features (lane, driver, vehicle, time-of-day averages, distance); no model -> no prediction",
    steps=["1. You pick origin, destination, driver, vehicle and departure time.", "2. The service looks up the lane, driver, vehicle and hour/day averages.",
           "3. A trained model would turn these into minutes.", "4. With no model the result is empty and the page says the model is not trained."],
    fields=FL["dur"] + FL["km"] + FL["start"] + [RSUM, DSUM, VSUM, MLM],
    example=ex("Trip Z 30054641", Z_IN + [model_rows("eta_predictor")], "no model -> no arithmetic", "null",
               screen=fmt(etaZ["predicted_duration_minutes"]), api_field="predicted_duration_minutes",
               api_note=ML + "POST /ml/predict/eta {origin JAMSHEDPUR, destination KANPUR, driver_id 2993, vehicle_id 2503, trip_start 2026-09-25T21:31:50}"),
    rules=["No model file -> prediction is empty (ml_service/app/serving/model_server.py:79-81)",
           "Empty prediction -> page shows 'ETA model is not trained - no prediction available.' (frontend/src/pages/ml/ETAPredictor.tsx:74)",
           "Model features: hour, weekday, month, lane/driver/vehicle/time-pattern averages, distance (ml_service/app/features/feature_engineering.py:169-178)",
           R_ELIG, R_ZONAL],
    caveats=["For a lane with no history the service falls back to a road-distance estimate from a public map service (ml_service/app/serving/model_server.py:173)."],
    unverified=[])
H["eta_feats"] = dict(
    plain="Next to a prediction the page shows the lane's and the driver's usual duration, so you can judge whether the estimate is sensible.",
    formula="route_avg_duration = lane summary AVG(trip_duration_minutes); driver_avg_duration = driver summary AVG(trip_duration_minutes) — both over eligible zonal trips",
    steps=["1. Read the lane's row from the lane summary (all consignors).", "2. Read the driver's and vehicle's rows from their summaries.",
           "3. Read the lane's average for that hour and weekday, if at least 2 trips exist."],
    fields=FL["dur"] + FL["speed"] + FL["met"] + [RSUM, DSUM, VSUM],
    example=ex("Trip Z 30054641", Z_IN[3:8] + [inp("Driver 2993 average duration (min)", f"SELECT ROUND(AVG(t.trip_duration_minutes), 2) FROM {Z} t WHERE t.driver_id = 2993 AND {BASE}", 2)],
               "lane average read directly", Z_IN[4][1], screen=fmt(etaZ["route_avg_duration"], 2), api_field="route_avg_duration",
               api_note=ML + "POST /ml/predict/eta for Trip Z (see eta_pred)"),
    rules=["Summaries are read at the all-consignor level (cnr_id = 0) (ml_service/app/features/feature_engineering.py:46,73,99)",
           "Hour/weekday pattern used only when it has a row (ml_service/app/features/feature_engineering.py:114-131)"],
    caveats=["Shown on screen only next to a prediction, so it is hidden until the model is trained.",
             "Trip Z's driver and vehicle each have a single eligible trip, so their averages are just Trip Z itself (see inputs)."],
    unverified=[])
H["eta_claims"] = dict(
    plain="The page no longer shows accuracy claims. Accuracy figures will appear in the Model Registry only after a real training run measures them.",
    formula="Training size = zonal trips with a known arrival, duration > 0 and < 50,000 minutes and a departure time",
    steps=["1. Count trips the ETA model would learn from.", "2. No stored accuracy metric exists, so none is shown."],
    fields=FL["dur"] + FL["eds"] + [MLM],
    example=ex("All zonal history", [inp("Eligible ETA training trips", f"SELECT COUNT(*) FROM {Z} t WHERE {BASE} AND t.trip_duration_minutes < 50000 AND t.trip_start IS NOT NULL"),
                                     inp("Stored metrics rows", "SELECT COUNT(*) FROM ml_models WHERE metrics IS NOT NULL")],
               "count of rows", "0", screen="0", api_field="(no metric shown)", api_note="Source check: ETAPredictor.tsx has no hard-coded R2/MAE/500K/43% text (proof JSON)"),
    rules=["Training rows: duration known, < 50,000 min, arrival known (ml_service/app/models/eta_predictor.py:64-68)"],
    caveats=[], unverified=[])

# ================================================================ SLA
H["sla_preview"] = dict(H["rp_trips"], plain="The same lane history panel as on the ETA tab, shown before you ask for an on-time probability.")
H["sla_prob"] = dict(
    plain="Once trained, this model gives the chance (0-100 %) that a planned trip arrives by its promised time. " + NOTRAINED,
    formula="On-time probability = trained classifier's probability that eta_met = 1, from 21 features",
    steps=["1. You pick lane, driver, vehicle and departure.", "2. The service gathers lane, driver, vehicle, time-pattern and driver-on-this-lane history.",
           "3. A trained classifier would return a probability; none exists, so the service answers 'not loaded'."],
    fields=FL["met"] + FL["eta"] + FL["arr"] + [RSUM, DSUM, VSUM, MLM],
    example=ex("Trip Z 30054641", Z_IN + [model_rows("sla_predictor")], "no model -> no arithmetic", "not trained",
               screen=nt(r_sla), api_field="detail",
               api_note=ML + "POST /ml/predict/sla for Trip Z's lane/driver/vehicle/departure -> " + msg(r_sla)),
    rules=["Model not loaded -> HTTP 404 with the reason, shown as an error (ml_service/app/main.py:218, frontend/src/pages/ml/SLAPredictor.tsx:51)",
           "Learns only from trips whose on-time result is known (ml_service/app/models/sla_predictor.py:78-82)",
           "Features include the driver's own record on this lane (ml_service/app/models/sla_predictor.py:27-39)", R_ZONAL],
    caveats=["When trained, its test scores will look better than reality because lane and driver averages include the trip being tested (finding ML-21)."],
    unverified=[])
H["sla_verdict"] = dict(
    plain="A one-line verdict, 'Likely on time' or 'May be delayed', that follows the probability. " + NOTRAINED,
    formula="Verdict = 'on_time' if the model predicts class 1, else 'likely_delayed'",
    steps=["1. Model predicts on-time (1) or late (0).", "2. Page shows 'Likely on time' for on_time, otherwise 'May be delayed'."],
    fields=FL["met"] + [MLM],
    example=ex("Trip Z 30054641", [Z_IN[2], model_rows("sla_predictor")], "no model -> no arithmetic", "not trained",
               screen=nt(r_sla), api_field="detail", api_note=ML + "POST /ml/predict/sla -> " + msg(r_sla)),
    rules=["Labels come from the model's class (ml_service/app/models/sla_predictor.py:401)", "Page checks for 'on_time' (frontend/src/pages/ml/SLAPredictor.tsx:146-148)"],
    caveats=[], unverified=[])
H["sla_factors"] = dict(
    plain="Plain-text reasons behind the risk, such as a weak on-time record on the lane. " + NOTRAINED,
    formula="List of reason strings returned with the prediction",
    steps=["1. The service compares the trip's features with thresholds.", "2. It returns the reasons as text; the page lists them."],
    fields=[RSUM, DSUM, MLM],
    example=ex("Trip Z 30054641", [model_rows("sla_predictor")], "no model -> no arithmetic", "not trained",
               screen=nt(r_sla), api_field="detail", api_note=ML + "POST /ml/predict/sla -> " + msg(r_sla)),
    rules=["Reasons are returned only with a prediction (ml_service/app/models/sla_predictor.py:398-405)"], caveats=[], unverified=[])
H["sla_train"] = dict(
    plain="How much history the on-time model will learn from: one row per zonal trip whose on-time result is known.",
    formula="Training rows = zonal trips with eta_met known, arrival known, duration > 0 and a departure time",
    steps=["1. Take zonal trips with a known on-time result.", "2. Keep those with a positive duration and a departure time.", "3. Hold back 20 % (stratified) to measure accuracy."],
    fields=FL["met"] + FL["dur"] + FL["eds"],
    example=ex("All zonal history", [inp("SLA training trips", f"SELECT COUNT(*) FROM {Z} t WHERE {BASE} AND t.eta_met IS NOT NULL AND t.trip_start IS NOT NULL"),
                                     inp("of which on time", f"SELECT SUM(t.eta_met = 1) FROM {Z} t WHERE {BASE} AND t.eta_met IS NOT NULL AND t.trip_start IS NOT NULL")],
               "count of rows", None, api_note="in-process ml_service.app.models.sla_predictor.fetch_sla_training_data -> len"),
    rules=["Selection (ml_service/app/models/sla_predictor.py:78-82)"],
    caveats=["Metrics will be optimistic until lane/driver averages exclude the trip being tested (finding ML-21)."], unverified=[])
from ml_service.app.models import sla_predictor  # noqa: E402
_n = str(len(sla_predictor.fetch_sla_training_data(conn)))
H["sla_train"]["example"].update(result=H["sla_train"]["example"]["inputs"][0][1], screen=_n, api_field="len(rows)")

# ================================================================ Anomaly
an_in = [inp("Trip Z duration (min)", f"SELECT t.trip_duration_minutes {TRIPZ}", 2),
         inp("Lane average duration (min)", f"SELECT ROUND(AVG(t.trip_duration_minutes), 2) {LANE} AND {BASE}", 2),
         inp("Trip Z delay (min)", f"SELECT t.eta_delay_minutes {TRIPZ}", 2),
         inp("Trip Z departure hour", f"SELECT HOUR(t.trip_start) {TRIPZ}"),
         model_rows("anomaly_detector")]
H["an_tiles"] = dict(
    plain="Once trained, a scan looks at recent trips and flags the ones that look unusual for their lane. " + NOTRAINED,
    formula="Trips Scanned = recent zonal trips not yet alerted; Anomalies Found = trips the trained IsolationForest marks unusual; Alerts Created = alerts written",
    steps=["1. Take zonal trips that departed in the last N days (default 7) with a known arrival and no anomaly alert yet.",
           "2. For each, compute 6 features: duration, delay, duration ÷ lane average, delay ÷ lane average, hours from midnight, night trip.",
           "3. A trained model scores them; with no model the scan stops and says so."],
    fields=FL["dur"] + FL["delay"] + FL["start"] + [RSUM, MLM],
    example=ex("Trip Z 30054641", an_in, f"duration ratio = {an_in[0][1]} ÷ {an_in[1][1]}", "not trained", screen=nt(r_an),
               api_field="error", api_note=ML + "POST /ml/scan/anomalies?days=7 -> " + msg(r_an)),
    rules=["Scan window is relative to now (ml_service/app/models/anomaly_detector.py:95)", "Trips already alerted are skipped (ml_service/app/models/anomaly_detector.py:96-99)",
           "Features (ml_service/app/models/anomaly_detector.py:23-30,106-124)", "No model -> error message, shown on the page (ml_service/app/models/anomaly_detector.py:272, frontend/src/pages/ml/AnomalyScanner.tsx:38)"],
    caveats=["The 'What Gets Flagged' card on the page lists fixed rules (speed, distance, 3x duration) that the model does not use (finding ML-24)."],
    unverified=["How many trips a 7-day scan would cover is not shown here: the window moves with the clock and the latest zonal trips are older than 7 days."])
H["an_sev"] = dict(
    plain="Splits flagged trips into high, medium and low by how unusual they are. " + NOTRAINED,
    formula="score < 0.70 -> low; < 0.85 -> medium; otherwise high (score scaled 0-1)",
    steps=["1. Each flagged trip gets a 0-1 score.", "2. It is banded low / medium / high.", "3. At most the 200 highest-scoring trips are alerted and banded."],
    fields=[MLM], example=ex("Registry today", [model_rows("anomaly_detector")], "no model -> no arithmetic", "not trained", screen=nt(r_an),
                             api_field="error", api_note=ML + "POST /ml/scan/anomalies?days=7"),
    rules=["Bands (ml_service/app/models/anomaly_detector.py:324)", "Cap of 200 alerted trips (ml_service/app/models/anomaly_detector.py:314)"],
    caveats=["The chips cover at most 200 trips even if more are flagged (finding ML-19)."], unverified=[])
H["an_list"] = dict(
    plain="The most unusual trips with driver, lane, actual and typical duration and score. " + NOTRAINED,
    formula="Top 20 alerted trips by score, with route_avg_min from the lane summary",
    steps=["1. Sort alerted trips by score.", "2. Show the first 20 with their lane average for comparison."],
    fields=FL["dur"] + FL["drv"] + [RSUM, MLM],
    example=ex("Trip Z 30054641", an_in[:2] + [an_in[4]], "no model -> no arithmetic", "not trained", screen=nt(r_an), api_field="error",
               api_note=ML + "POST /ml/scan/anomalies?days=7"),
    rules=["First 20 alerted trips, highest score first (ml_service/app/models/anomaly_detector.py:314,359-360)"], caveats=[], unverified=[])

# ================================================================ Driver scorer
ds_in = [inp("Drivers with at least 3 eligible zonal trips", f"SELECT COUNT(*) FROM (SELECT t.driver_id FROM {Z} t JOIN drivers d ON d.id = t.driver_id WHERE {BASE} GROUP BY t.driver_id HAVING COUNT(*) >= 3) x"),
         inp("Eligible trips by Trip Z's driver (2993)", f"SELECT COUNT(*) FROM {Z} t WHERE t.driver_id = 2993 AND {BASE}"),
         inp("Stored driver scores", "SELECT COUNT(*) FROM predictions WHERE prediction_type = 'driver_score'"),
         model_rows("driver_scorer")]
H["ds_board"] = dict(
    plain="Once scored, ranks drivers 0-100 on on-time record, speed, consistency, experience and efficiency. No scoring run has happened, so the list is empty.",
    formula="Score = 0.35 × ETA (smoothed) + 0.15 × speed + 0.20 × consistency + 0.20 × experience + 0.10 × efficiency − safety penalty, clipped to 0-100",
    steps=["1. Take drivers with at least 3 eligible zonal trips.", "2. Score each component 0-100.", "3. Weight and add them, subtract the penalty.", "4. Rank by score."],
    fields=FL["drv"] + FL["met"] + FL["dur"] + FL["speed"] + FL["km"] + FL["delay"] + [DSUM, MLM],
    example=ex("Trip Z 30054641", ds_in, "no scoring run -> no arithmetic", ds_in[2][1], screen=fmt(scores["count"]), api_field="count",
               api_note=ML + "GET /ml/drivers/scores?limit=200"),
    rules=["Drivers need at least 3 eligible trips (ml_service/app/models/driver_scorer.py:39,62)", "Weights (ml_service/app/models/driver_scorer.py:161-168)",
           "Speed is judged against a 45 km/h optimum (ml_service/app/models/driver_scorer.py:119)"],
    caveats=["Trip Z's driver has fewer than 3 eligible trips (see inputs), so he would not be ranked.",
],
    unverified=["Whether the 45 km/h optimum scores most drivers low on speed (door-to-door speeds) is not shown here."])
H["ds_legend"] = dict(
    plain="Colour band per driver: low risk above 75, medium 55-75, high 35-55, critical 35 and below.",
    formula="Risk band = cut(score, at 35 / 55 / 75)", steps=["1. Take the composite score.", "2. Place it in its band."],
    fields=[D("Composite score", "ml_service/app/models/driver_scorer.py:161-168", "the driver's 0-100 score")],
    example=ex("Code check", [inp("Lowest score in the 'low risk' band (exclusive)", "SELECT 75")], "band edge", "75", screen="75", api_field="legend 'Score above 75'",
               api_note="Source check: frontend/src/pages/ml/DriverScorer.tsx:90 vs ml_service/app/models/driver_scorer.py:173"),
    rules=["Bins -1/35/55/75/101 (ml_service/app/models/driver_scorer.py:173)", "Legend and colours use the same edges (frontend/src/pages/ml/DriverScorer.tsx:51,90-93)"],
    caveats=[], unverified=[])
H["ds_bars"] = dict(
    plain="Small bars show each component score out of 100.", formula="Bar width = min(100, component score) %",
    steps=["1. Take a component score (0-100).", "2. Draw it as a bar of that percentage."],
    fields=[D("Component scores", "ml_service/app/models/driver_scorer.py:52-89", "ETA, speed, consistency scores")],
    example=ex("Code check", [inp("Maximum bar width (%)", "SELECT 100")], "cap", "100", screen="100", api_field="style.width cap",
               api_note="Source check: frontend/src/pages/ml/DriverScorer.tsx:141"),
    rules=["Width capped at 100 % (frontend/src/pages/ml/DriverScorer.tsx:141)"], caveats=[], unverified=[])
H["ds_weights"] = dict(
    plain="Explains how much each part counts in the driver score.", formula="ETA 35 %, Experience 20 %, Consistency 20 %, Speed 15 %, Efficiency 10 %",
    steps=["1. The card lists the five weights used in the formula."],
    fields=[D("Weights", "ml_service/app/models/driver_scorer.py:161-168", "share of each component")],
    example=ex("Code check", [inp("Sum of weights (%)", "SELECT 35 + 20 + 20 + 15 + 10")], "35 + 20 + 20 + 15 + 10", "100", screen="100", api_field="card weights total",
               api_note="Source check: frontend/src/pages/ml/DriverScorer.tsx:73-79"),
    rules=["Weights (ml_service/app/models/driver_scorer.py:161-168)"], caveats=[], unverified=[])

# ================================================================ Fatigue
fz = [inp("Trip Z driver's trips in the 24 h before his last trip", f"SELECT COUNT(*) FROM {Z} t WHERE t.driver_id = 2993 AND {BASE} AND t.trip_start >= (SELECT MAX(x.trip_start) FROM {Z} x WHERE x.driver_id = 2993 AND x.eta_data_status = 'available' AND x.trip_duration_minutes > 0) - INTERVAL 24 HOUR"),
      inp("Hours of those trips", f"SELECT ROUND(SUM(t.trip_duration_minutes) / 60, 2) FROM {Z} t WHERE t.driver_id = 2993 AND {BASE} AND t.trip_start >= (SELECT MAX(x.trip_start) FROM {Z} x WHERE x.driver_id = 2993 AND x.eta_data_status = 'available' AND x.trip_duration_minutes > 0) - INTERVAL 24 HOUR", 2),
      inp("Trip Z departure hour (night = 22:00-05:59)", f"SELECT HOUR(t.trip_start) {TRIPZ}"),
      model_rows("fatigue_predictor")]
H["fat_counts"] = dict(
    plain="Once trained, sorts drivers into critical, high, medium and low fatigue risk from recent driving hours, trip count, night trips and days in a row. " + NOTRAINED,
    formula="Fatigue score: >10 h driving in 24 h +3 (>7 h +2); ≥4 trips in 24 h +2; ≥3 night trips in 7 days +1; ≥7 days in a row +2 (≥5 +1). Band: ≥7 critical, ≥5 high, ≥3 medium, else low",
    steps=["1. For each driver take his zonal trips with a known arrival.", "2. Measure the 24 h and 7 days before his own latest trip.",
           "3. Add the points above.", "4. Band the total; a trained model learns to reproduce this."],
    fields=FL["drv"] + FL["start"] + FL["dur"] + [MLM],
    example=ex("Trip Z 30054641 (driver 2993)", fz, (f"{fz[1][1]} > 10, so +3 points for hours" if float(fz[1][1]) > 10 else f"{fz[1][1]} > 7, so +2 points for hours" if float(fz[1][1]) > 7 else f"{fz[1][1]} <= 7, so 0 points for hours"), "not trained",
               screen=nt(r_fat), api_field="detail", api_note=ML + "GET /ml/drivers/fatigue -> " + msg(r_fat)),
    rules=["Windows end at the driver's own latest trip, not today (ml_service/app/models/fatigue_predictor.py:85-88)",
           "Points (ml_service/app/models/fatigue_predictor.py:152-163)", "Bands (ml_service/app/models/fatigue_predictor.py:400-406)",
           "Night = start hour 22-05 (ml_service/app/models/fatigue_predictor.py:106)"],
    caveats=["Because hours add up whole trips that started in the window, a driver can show more than 24 hours in '24 h' — Trip Z's driver shows the 'Hours of those trips' input above (finding ML-12).",
             "This is not a live view: each driver is judged on his last active day."],
    unverified=[])
H["fat_list"] = dict(
    plain="Names the critical and high-risk drivers with their hours, trips, streak and night trips. " + NOTRAINED,
    formula="Critical list + high list, up to 20 each",
    steps=["1. Take drivers in the critical and high bands.", "2. Show their 24 h hours, trips, consecutive days, night trips."],
    fields=FL["drv"] + [MLM],
    example=ex("Registry today", [model_rows("fatigue_predictor")], "no model -> no arithmetic", "not trained",
               screen=nt(r_fat), api_field="detail", api_note=ML + "GET /ml/drivers/fatigue"),
    rules=["Only critical and high drivers are returned (ml_service/app/models/fatigue_predictor.py:400-406)"],
    caveats=["The Medium and Low buttons will show an empty list because those drivers are not returned."], unverified=[])
H["fat_card"] = dict(
    plain="Lists the exact fatigue rules the model scores.", formula="Same rules as the fatigue score",
    steps=["1. The card repeats the point rules and the bands."],
    fields=[D("Fatigue rules", "ml_service/app/models/fatigue_predictor.py:152-163", "points per rule")],
    example=ex("Code check", [inp("Hours threshold for +3 points", "SELECT 10")], "threshold", "10", screen="10", api_field="card '>10 hours driving in 24h'",
               api_note="Source check: frontend/src/pages/ml/FatigueMonitor.tsx:70"),
    rules=["Hours rule (ml_service/app/models/fatigue_predictor.py:152-155)"], caveats=[], unverified=[])

# ================================================================ Recommender
H["rec_preview"] = dict(H["rp_trips"], plain="The same lane history panel as on the ETA tab, shown before recommending drivers.")
rec_in = [inp("Drivers with at least 2 eligible trips on Trip Z's lane", f"SELECT COUNT(*) FROM (SELECT t.driver_id {LANE} AND {BASE} GROUP BY t.driver_id HAVING COUNT(*) >= 2) x"),
          inp("Trip Z's driver's eligible trips on the lane", f"SELECT COUNT(*) {LANE} AND {BASE} AND t.driver_id = 2993"),
          model_rows("driver_recommender")]
H["rec_lists"] = dict(
    plain="Once trained, suggests the best drivers for a lane from their record on that lane (or similar lanes). " + NOTRAINED,
    formula="Score = 0.25 × lane experience + 0.30 × smoothed on-time + 0.15 × speed + 0.10 × consistency + 0.20 × overall experience",
    steps=["1. Take each driver's eligible zonal trips on the lane (at least 2).", "2. Score experience, on-time, speed, consistency.",
           "3. Rank; drivers on similar-distance lanes are listed separately."],
    fields=FL["drv"] + FL["met"] + FL["speed"] + FL["dur"] + [DSUM, MLM],
    example=ex("Lane of Trip Z", rec_in, "no model -> no arithmetic", "not trained",
               screen=nt(r_rec), api_field="detail", api_note=ML + "POST /ml/recommend/drivers {JAMSHEDPUR, KANPUR} -> " + msg(r_rec)),
    rules=["At least 2 trips on the lane (ml_service/app/models/driver_recommender.py:48)", "Weights (ml_service/app/models/driver_recommender.py:220-226)"],
    caveats=["Trip Z's driver has fewer than 2 eligible trips on the lane (see inputs), so he would not be recommended for it."], unverified=[])

# ================================================================ Demand
dem_in = [inp("Zonal trips departing 25 Sep (all lanes)", f"SELECT COUNT(*) FROM {Z} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id WHERE t.trip_start >= '2026-09-25' AND t.trip_start < '2026-09-26'"),
          inp("of which on Trip Z's lane", f"SELECT COUNT(*) {LANE}{DAY}"),
          inp("Days with zonal trips", f"SELECT COUNT(DISTINCT DATE(t.trip_start)) FROM {Z} t")]
H["dem_hist"] = dict(
    plain="The daily count of dispatched trips per lane that the demand forecast learns from. It is the history behind 'trips per day'.",
    formula="Daily volume = COUNT of zonal trips per departure date and lane (every dispatched trip, arrived or not)",
    steps=["1. Take every zonal trip with a departure time.", "2. Group by departure date and lane.", "3. Count trips in each group."],
    fields=FL["start"] + FL["org"] + FL["dest"] + FL["scope"],
    example=ex("ZONAL 2026-09-25", dem_in, "count of trips that day", dem_in[0][1], screen=str(dm_day), api_field="sum(trip_count) for 2026-09-25",
               api_note="in-process ml_service.app.models.demand_forecaster.fetch_demand_data"),
    rules=["Every dispatched zonal trip counts, arrived or not (ml_service/app/models/demand_forecaster.py:33-38)"],
    caveats=["Days with no data in the history are missing data, not zero demand, and are not filled with zeros (finding ML-22)."], unverified=[])
H["dem_fleet"] = dict(
    plain="Once trained, predicts the fleet's trips for each of the next 7 days, the trend and the growth rate. " + NOTRAINED,
    formula="Next-day trips = 0.6 × regression forecast + 0.4 × exponential smoothing; growth = recent 7-day daily average ÷ historical daily average − 1",
    steps=["1. Build the daily trip history (see 'Historical daily volume').", "2. Fit a regression and a smoothing curve.", "3. Blend 60/40 for each of the next 7 days."],
    fields=FL["start"] + [MLM],
    example=ex("ZONAL 2026-09-25", dem_in[:1] + [model_rows("demand_forecaster")], "no model -> no arithmetic", "not trained",
               screen=nt(r_fc), api_field="detail", api_note=ML + "GET /ml/forecast/trips -> " + msg(r_fc)),
    rules=["Blend (ml_service/app/models/demand_forecaster.py:185)", "Not loaded -> 404 shown on the page (ml_service/app/main.py:380, frontend/src/pages/ml/DemandForecaster.tsx:37)"],
    caveats=["No accuracy measure exists for this model."], unverified=[])
H["dem_routes"] = dict(
    plain="Once trained, a week-ahead forecast per lane with trend. " + NOTRAINED,
    formula="Per lane: 0.6 × regression + 0.4 × exponential smoothing for each of the next 7 days",
    steps=["1. Take each lane's daily history.", "2. Forecast 7 days.", "3. Sum to the week."],
    fields=FL["org"] + FL["dest"] + FL["start"] + [MLM],
    example=ex("Lane of Trip Z, 25 Sep", [dem_in[1], model_rows("demand_forecaster")], "no model -> no arithmetic", "not trained", screen=nt(r_dem),
               api_field="error", api_note=ML + "GET /ml/forecast/demand -> " + msg(r_dem)),
    rules=["Blend per lane (ml_service/app/models/demand_forecaster.py:123)"],
    caveats=["A lane's historical average is taken over days it had trips, so lanes with few trip days look busier than they are."], unverified=[])

# ================================================================ Route optimizer
H["ro_preview"] = dict(H["rp_trips"], plain="The same lane history panel as on the ETA tab, shown before optimising a route.")
H["ro_tiles"] = dict(
    plain="Once trained, suggests the quickest path between two places, possibly via other stops, with distance, time and on-time rate. " + NOTRAINED,
    formula="Best path = shortest path over lanes weighted by average duration; Distance = sum of lane average km; Efficiency = direct lane on-time %",
    steps=["1. Build a network of lanes from eligible zonal trips.", "2. Weight each lane by its average duration.", "3. Find the quickest path."],
    fields=FL["org"] + FL["dest"] + FL["dur"] + FL["km"] + FL["met"] + [MLM],
    example=ex("Lane of Trip Z", Z_IN[3:6] + [model_rows("route_optimizer")], "no model -> no arithmetic", "not trained",
               screen=nt(r_opt), api_field="detail", api_note=ML + "POST /ml/optimize/route {JAMSHEDPUR, KANPUR} -> " + msg(r_opt)),
    rules=["Lane on-time stored as 0 when no outcome is known (ml_service/app/models/route_optimizer.py:300)", R_ZONAL],
    caveats=["'Efficiency' is the lane's on-time rate, not fuel or distance efficiency (finding ML-20)."], unverified=[])
ro_in = [inp("Eligible zonal trips leaving JAMSHEDPUR", f"SELECT COUNT(*) FROM {Z} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id WHERE lo.name = 'JAMSHEDPUR' AND {BASE}"),
         inp("Eligible zonal trips arriving at JAMSHEDPUR", f"SELECT COUNT(*) FROM {Z} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id WHERE ld.name = 'JAMSHEDPUR' AND {BASE}"),
         model_rows("route_optimizer")]
H["ro_hubs"] = dict(
    plain="Once trained, lists the busiest locations and how balanced their in- and out-traffic is. " + NOTRAINED,
    formula="Total = outgoing + incoming trips (locations with ≥ 100); Score = smaller of in/out ÷ larger × 100",
    steps=["1. Count eligible zonal trips leaving and arriving at each location.", "2. Keep locations with at least 100 in total.", "3. Score = in/out balance."],
    fields=FL["org"] + FL["dest"] + [MLM],
    example=ex("JAMSHEDPUR (Trip Z's origin)", ro_in, f"{ro_in[0][1]} + {ro_in[1][1]}", "not trained", screen=nt(r_hub), api_field="error",
               api_note=ML + "GET /ml/optimize/hubs -> " + msg(r_hub) + f"; hub input for JAMSHEDPUR outgoing = {hubs_jam_out}"),
    rules=["≥ 100 trips (ml_service/app/models/route_optimizer.py:327)", "Score formula (ml_service/app/models/route_optimizer.py:332)",
           "Section hidden while the model is missing (frontend/src/pages/ml/RouteOptimizer.tsx:35)"],
    caveats=["'Score' measures balance between arrivals and departures, not importance (finding ML-20)."], unverified=[])
H["ro_graph"] = dict(
    plain="The trip history the route optimiser learns lane travel times from: one row per eligible zonal trip.",
    formula="Rows = zonal trips with known arrival, duration > 0 and < 50,000 min and a departure time",
    steps=["1. Take eligible zonal trips.", "2. Attach lane, driver and vehicle averages.", "3. Hold back 20 % to measure accuracy."],
    fields=FL["dur"] + FL["org"] + FL["dest"] + [DSUM, VSUM],
    example=ex("All zonal history", [inp("Route optimizer training trips", f"SELECT COUNT(*) FROM {Z} t WHERE {BASE} AND t.trip_duration_minutes < 50000 AND t.trip_start IS NOT NULL")],
               "count of rows", None, api_note="in-process ml_service.app.models.route_optimizer.fetch_route_graph_data -> len"),
    rules=["Selection (ml_service/app/models/route_optimizer.py:55-59)"],
    caveats=["The lane average used as a feature includes the trip being tested (finding ML-21)."], unverified=[])
_n = str(len(route_optimizer.fetch_route_graph_data(conn)))
H["ro_graph"]["example"].update(result=H["ro_graph"]["example"]["inputs"][0][1], screen=_n, api_field="len(rows)")

# ================================================================ Client forecast
cne = one(f"SELECT c.cne_name FROM {Z} t JOIN customers c ON c.id = t.customer_id WHERE t.dispatch_entry_no = '30054641'")
CJ = (f"FROM {Z} t JOIN customers c ON c.id = t.customer_id JOIN locations lo ON lo.id = t.origin_id "
      "JOIN locations ld ON ld.id = t.destination_id WHERE t.trip_start IS NOT NULL")
cl_in = [inp("Trip Z consignee", f"SELECT c.cne_name FROM {Z} t JOIN customers c ON c.id = t.customer_id WHERE t.dispatch_entry_no = '30054641'"),
         inp("Zonal trips for that consignee (all dates)", f"SELECT COUNT(*) {CJ} AND c.cne_name = '{cne}'"),
         inp("Days on which it received trips", f"SELECT COUNT(DISTINCT DATE(t.trip_start)) {CJ} AND c.cne_name = '{cne}'"),
         model_rows("client_demand_forecaster"),
         inp("Consignees with at least 30 active days", f"SELECT COUNT(*) FROM (SELECT c.cne_name {CJ} GROUP BY c.cne_name HAVING COUNT(DISTINCT DATE(t.trip_start)) >= 30) x")]
H["cl_list"] = dict(
    plain="Once trained, lists each client (consignee) with total trips, trips per week, active weeks and trend. " + NOTRAINED,
    formula="Total trips = COUNT of zonal trips per consignee name; avg/week = total ÷ weeks between first and last trip",
    steps=["1. Take every zonal trip with a consignee and a departure.", "2. Group by consignee.", "3. Count trips, weeks and the busiest lanes."],
    fields=FL["cne"] + FL["start"] + FL["org"] + FL["dest"] + [MLM],
    example=ex(f"Trip Z's consignee {cne}", cl_in, "count of trips", cl_in[1][1], screen=str(prof[cne]["total_trips"]), api_field=f"profiles['{cne}'].total_trips",
               api_note=ML + "GET /ml/clients -> " + msg(r_cl) + "; profile computed in-process with client_demand_forecaster.build_client_profiles"),
    rules=["One row per trip, every dispatched zonal trip (ml_service/app/models/client_demand_forecaster.py:62-67)",
           "Not loaded -> 404 shown on the page (ml_service/app/main.py:398, frontend/src/pages/ml/ClientForecast.tsx:36,122)"],
    caveats=["'Client' means the consignee (who receives the goods), not the transporter."], unverified=[])
H["cl_fc"] = dict(
    plain="Once trained, next-week trips per day for each client and whether the client is growing. " + NOTRAINED,
    formula="Per client: 0.6 × regression + 0.4 × exponential smoothing on daily trips; only clients with at least 30 active days",
    steps=["1. Keep clients with at least 30 days of trips.", "2. Forecast each of the next 7 days.", "3. Compare with a month ago for the trend."],
    fields=FL["cne"] + FL["start"] + [MLM],
    example=ex(f"Trip Z's consignee {cne}", cl_in[1:], f"{cl_in[2][1]} days is below 30, so not forecast", "not trained", screen=nt(r_clf),
               api_field="detail", api_note=ML + "GET /ml/clients/forecast -> " + msg(r_clf)),
    rules=["At least 30 active days (ml_service/app/models/client_demand_forecaster.py:157)", "Blend (ml_service/app/models/client_demand_forecaster.py:220)"],
    caveats=["Only clients with at least 30 active days get a forecast (see the 'clients with >= 30 active days' input)."], unverified=[])

# ================================================================ Registry
H["reg_models"] = dict(H["hub_models"], plain="Lists every trained model version with its metrics. Empty today because nothing is trained.")
rd_in = [inp("Trips (all feeds)", "SELECT COUNT(*) FROM trips"),
         inp("Zonal trips with a positive duration", f"SELECT COUNT(*) FROM {Z} t WHERE t.trip_duration_minutes > 0"),
         inp("Driver summary rows (all consignors)", "SELECT COUNT(*) FROM driver_summary WHERE cnr_id = 0"),
         inp("Drivers with eligible zonal trips (raw)", f"SELECT COUNT(DISTINCT t.driver_id) FROM {Z} t JOIN drivers d ON d.id = t.driver_id WHERE {BASE}")]
H["reg_ready"] = dict(
    plain="Shows whether there is enough data to train: counts of trips, drivers, vehicles, lanes and daily stats.",
    formula="Each count = COUNT(*) of the table; summary tables count only the all-consignor rows; ready = ≥100 trips with duration, ≥10 drivers and ≥10 lanes",
    steps=["1. Count rows in trips, drivers, vehicles, locations and route time patterns.", "2. Count all-consignor rows in each summary.",
           "3. Count zonal trips with a duration.", "4. Ready when the thresholds are met."],
    fields=FL["dur"] + FL["scope"] + [DSUM, RSUM, VSUM],
    example=ex("Database today", rd_in, "count of rows", rd_in[1][1], screen=str(ready["trips_with_duration"]), api_field="trips_with_duration",
               api_note=ML + "GET /ml/training/readiness"),
    rules=["Summary tables counted at cnr_id = 0 (ml_service/app/training/train_pipeline.py:389-393)", "Ready thresholds (ml_service/app/training/train_pipeline.py:407-411)",
           "'trips' counts every feed; 'trips_with_duration' only zonal (ml_service/app/training/train_pipeline.py:386-404)"],
    caveats=["Once local trips are loaded, 'trips' will include them while the models use zonal trips only (finding ML-23)."], unverified=[])
H["reg_tiers"] = dict(
    plain="Which models retrain daily, weekly and monthly.", formula="Static card matching the training schedule",
    steps=["1. Daily: driver scorer, recommender, fatigue.", "2. Weekly: ETA, anomaly, demand, SLA, client forecast.", "3. Monthly: all 9."],
    fields=[D("Training tiers", "ml_service/app/training/train_pipeline.py:199-215", "schedule")],
    example=ex("Code check", [inp("Models in the monthly tier", "SELECT 9")], "count", "9", screen="9", api_field="TRAINING_TIERS.monthly.models.length",
               api_note="Source check: frontend/src/pages/ml/ModelRegistry.tsx:10-12 vs ml_service/app/training/train_pipeline.py:199-215"),
    rules=["Schedule (ml_service/app/training/train_pipeline.py:199-215)"], caveats=[], unverified=[])

# ================================================================ assemble in proof order
ORDER = ["hub_models", "hub_active", "hub_cards", "rp_trips", "rp_tiles", "rp_extremes", "rp_last5", "eta_pred", "eta_feats", "eta_claims",
         "sla_preview", "sla_prob", "sla_verdict", "sla_factors", "sla_train", "an_tiles", "an_sev", "an_list", "ds_board", "ds_legend",
         "ds_bars", "ds_weights", "fat_counts", "fat_list", "fat_card", "rec_preview", "rec_lists", "dem_fleet", "dem_hist", "dem_routes",
         "ro_preview", "ro_tiles", "ro_hubs", "ro_graph", "cl_list", "cl_fc", "reg_models", "reg_ready", "reg_tiers"]
assert len(ORDER) == len(PROOF["kpis"]), (len(ORDER), len(PROOF["kpis"]))
out = []
for key, pk in zip(ORDER, PROOF["kpis"]):
    h = H[key]
    e = {"menu": pk["menu"], "tab": pk["tab"], "kpi": pk["kpi"], **{k: h[k] for k in
         ("plain", "formula", "steps", "fields", "example", "rules", "caveats", "unverified")}}
    if "example_local" in h:
        e["example_local"] = h["example_local"]
    out.append(e)
dest = AUDIT / "handbook" / "08_ml.json"
dest.parent.mkdir(exist_ok=True)
with open(dest, "w", encoding="utf-8") as fh:
    json.dump({"area": PROOF["area"], "kpis": out}, fh, indent=1, ensure_ascii=False, default=str)
bad = [(e["tab"], e["kpi"], e["example"]["result"], e["example"]["screen"]) for e in out if e["example"]["result"] != e["example"]["screen"]]
print(f"wrote {dest}: {len(out)} KPIs; result != screen: {bad}")
