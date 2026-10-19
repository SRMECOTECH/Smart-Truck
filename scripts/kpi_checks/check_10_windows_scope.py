"""Date windows, trip_scope and all_trips on the zonal-store endpoints
(downstream audit items 1, 2 and 5b), checked against independent SQL on `trips`."""
import os
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, check, done, sql  # noqa: E402

BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
        "AND t.trip_duration_minutes > 0")
WINDOWS = {"Aug": ("2026-08-01", "2026-08-31"), "Sep": ("2026-09-01", "2026-09-30")}


def win(alias="t"):
    return f"{alias}.trip_start >= %s AND {alias}.trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"


def walk(path, key, **kw):
    rows, p = [], 1
    while True:
        r = api(path, page=p, limit=100, **kw)
        rows += r["data"]
        if p >= r["total_pages"] or not r["data"]:
            return r["total"], {(x[key] if isinstance(key, str) else tuple(x[k] for k in key)): x for x in rows}
        p += 1


for wn, (d0, d1) in WINDOWS.items():
    # ---- /drivers: membership, ETA-data trips, all trips, ETA rate per driver
    ref = {r["k"]: r for r in sql(f"""
        SELECT t.driver_id k, SUM({BASE}) n_eta, COUNT(*) n_all,
               ROUND(SUM(CASE WHEN {BASE} AND t.eta_met = 1 THEN 1 ELSE 0 END) /
                     NULLIF(SUM(CASE WHEN {BASE} THEN t.eta_met IS NOT NULL END), 0) * 100, 2) rate
        FROM (SELECT * FROM trips WHERE trip_scope = 'ZONAL') t JOIN drivers d ON d.id = t.driver_id WHERE {win()} GROUP BY t.driver_id""", (d0, d1))}
    ref_eta = {k: v for k, v in ref.items() if v["n_eta"]}
    for scope in ({}, {"consignor_id": 540}):
        total, rows = walk("/drivers", "driver_id", date_from=d0, date_to=d1, **scope)
        tag = f"{wn} /drivers {'cnr540' if scope else 'all'}"
        check(f"{tag}: total = drivers with an ETA-data trip", total, len(ref_eta))
        check(f"{tag}: same driver ids", sorted(rows) == sorted(ref_eta), True)
        check(f"{tag}: total_trips per driver (rows differing)",
              sum(int(rows[k]["total_trips"]) != int(ref_eta[k]["n_eta"]) for k in rows if k in ref_eta), 0)
        check(f"{tag}: all_trips per driver (rows differing)",
              sum(rows[k]["all_trips"] != ref_eta[k]["n_all"] for k in rows if k in ref_eta), 0)
        check(f"{tag}: eta_success_rate per driver (rows differing)",
              sum(abs(float(rows[k]["eta_success_rate"] or 0) - float(ref_eta[k]["rate"] or 0)) > 0.01
                  for k in rows if k in ref_eta), 0)

    # ---- /vehicles
    ref = {r["k"]: r for r in sql(f"""
        SELECT t.vehicle_id k, SUM({BASE}) n_eta, COUNT(*) n_all
        FROM (SELECT * FROM trips WHERE trip_scope = 'ZONAL') t JOIN vehicles v ON v.id = t.vehicle_id WHERE {win()} GROUP BY t.vehicle_id""", (d0, d1))}
    ref_eta = {k: v for k, v in ref.items() if v["n_eta"]}
    total, rows = walk("/vehicles", "vehicle_id", date_from=d0, date_to=d1)
    check(f"{wn} /vehicles: total", total, len(ref_eta))
    check(f"{wn} /vehicles: same ids", sorted(rows) == sorted(ref_eta), True)
    check(f"{wn} /vehicles: total_trips / all_trips (rows differing)",
          sum((int(rows[k]["total_trips"]), rows[k]["all_trips"]) != (int(ref_eta[k]["n_eta"]), ref_eta[k]["n_all"])
              for k in rows if k in ref_eta), 0)

    # ---- /routes
    ref = {(r["o"], r["d"]): r for r in sql(f"""
        SELECT lo.name o, ld.name d, SUM({BASE}) n_eta, COUNT(*) n_all FROM (SELECT * FROM trips WHERE trip_scope = 'ZONAL') t
        JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id
        WHERE {win()} GROUP BY lo.name, ld.name""", (d0, d1))}
    ref_eta = {k: v for k, v in ref.items() if v["n_eta"]}
    total, rows = walk("/routes", ("origin", "destination"), date_from=d0, date_to=d1)
    check(f"{wn} /routes: total lanes", total, len(ref_eta))
    check(f"{wn} /routes: trip_count / all_trips (rows differing)",
          sum((int(rows[k]["trip_count"]), rows[k]["all_trips"]) != (int(ref_eta[k]["n_eta"]), ref_eta[k]["n_all"])
              for k in rows if k in ref_eta), 0)

    # ---- /routes/detail: every part inside the window
    rd = api("/routes/detail", origin="JAMSHEDPUR", destination="GAMHARIA", date_from=d0, date_to=d1)
    r = ref.get(("JAMSHEDPUR", "GAMHARIA"), {"n_eta": 0, "n_all": 0})
    s = rd["summary"] or {}
    check(f"{wn} route detail GAMHARIA: summary.trip_count", s.get("trip_count") or 0, int(r["n_eta"]))
    check(f"{wn} route detail GAMHARIA: summary.all_trips", s.get("all_trips") or 0, r["n_all"])
    check(f"{wn} route detail GAMHARIA: recent trips all inside window",
          all(d0 <= x["trip_start"][:10] <= d1 for x in rd["recent_trips"]), True)
    check(f"{wn} route detail GAMHARIA: top-driver trips <= all trips",
          max([x["trip_count"] for x in rd["top_drivers"]] or [0]) <= r["n_all"], True)

    # ---- /consignees (+ detail)
    ref = {r["c"]: r["n"] for r in sql(f"""
        SELECT c.cne_name c, COUNT(*) n FROM (SELECT * FROM trips WHERE trip_scope = 'ZONAL') t JOIN customers c ON c.id = t.customer_id
        WHERE c.cne_name IS NOT NULL AND c.cne_name <> '' AND {win()} GROUP BY c.cne_name""", (d0, d1))}
    cl = {x["consignee"]: x["trips"] for x in api("/consignees", date_from=d0, date_to=d1)["data"]}
    check(f"{wn} /consignees: rows", len(cl), len(ref))
    check(f"{wn} /consignees: trips per consignee (rows differing)", sum(cl.get(k) != v for k, v in ref.items()), 0)
    td = api("/consignees/TATA%20STEEL%20LIMITED", date_from=d0, date_to=d1)
    check(f"{wn} TATA STEEL LIMITED detail: kpis.trips", td["kpis"]["trips"], ref.get("TATA STEEL LIMITED", 0))
    check(f"{wn} TATA detail: monthly trips sum = kpis.trips",
          sum(m["trips"] for m in td["monthly"]), td["kpis"]["trips"])

# ---- window spanning all time = stored summary (the two paths share one rulebook)
_, live = walk("/drivers", "driver_id", date_from="2000-01-01", date_to="2099-12-31")
_, stored = walk("/drivers", "driver_id")
cols = ["total_trips", "eta_success_rate", "avg_speed_kmph", "total_distance_km", "all_trips", "composite_score"]
check("all-time window = stored /drivers (cells differing)",
      sum(str(live[k].get(c)) != str(stored[k].get(c)) for k in stored for c in cols if k in live)
      + len(set(stored) ^ set(live)), 0)

# ---- 5b all_trips vs plain counts
u = api("/drivers", search="Unknown")["data"]
check("all_trips: driver 'Unknown'", next(x["all_trips"] for x in u if x["driver_name"] == "Unknown"),
      sql("SELECT COUNT(*) n FROM (SELECT * FROM trips WHERE trip_scope = 'ZONAL') t JOIN drivers d ON d.id = t.driver_id WHERE d.name = 'Unknown'")[0]["n"])
v = api("/vehicles", search="JH05DL3274")["data"][0]
check("all_trips: vehicle JH05DL3274", v["all_trips"],
      sql("SELECT COUNT(*) n FROM (SELECT * FROM trips WHERE trip_scope = 'ZONAL') t JOIN vehicles v ON v.id = t.vehicle_id WHERE v.asset_id = 'JH05DL3274'")[0]["n"])

# ---- 2 trip_scope: ZONAL = default; LOCAL / ALL served (since 2026-10-04 local
#      trips are mirrored into `trips`); an unknown value is a 400
PATHS = ["/trips", "/dashboard/top-drivers", "/consignees", "/consignees/TATA%20STEEL%20LIMITED",
         "/routes", "/routes/detail?origin=JAMSHEDPUR&destination=GAMHARIA", "/drivers", "/vehicles"]
for p in PATHS:
    path, _, q = p.partition("?")
    kw = dict(x.split("=") for x in q.split("&")) if q else {}
    check(f"trip_scope=ZONAL {path} = default", api(path, trip_scope="ZONAL", **kw) == api(path, **kw), True)
    for val, want in (("LOCAL", 200), ("ALL", 200), ("BOGUS", 400)):
        try:
            api(path, trip_scope=val, **kw)
            code = 200
        except urllib.error.HTTPError as e:
            code = e.code
        check(f"trip_scope={val} {path}", code, want)

# ---- local and all trips by driver / vehicle / lane on /tta/dashboard/group
S = dict(date_from="2026-09-01", date_to="2026-09-30", consignor_id=540)
for by, col in (("driver", "s_driver_name"), ("vehicle", "s_asset_id"), ("lane", None)):
    rows = api("/tta/dashboard/group", by=by, trip_scopes="LOCAL", **S)["rows"]
    expr = col or "CONCAT(s_org_node_name, ' → ', s_dest_node_name)"
    ref = sql(f"SELECT {expr} k, COUNT(*) n FROM tta_trips WHERE s_trip_scope = 'LOCAL' "
              f"AND dt_trip_start >= '2026-09-01' AND dt_trip_start < '2026-10-01' AND {col or 's_org_node_name'} IS NOT NULL "
              f"GROUP BY k ORDER BY n DESC LIMIT 1")[0]
    top = rows[0]
    check(f"group by={by} LOCAL Sep: top row", (top["name"], top["trips"]), (ref["k"], ref["n"]))

done()
