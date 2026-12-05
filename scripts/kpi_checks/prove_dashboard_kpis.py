"""Recompute /tta/dashboard/kpis in plain SQL and compare with the app.
Usage: python scripts/kpi_checks/prove_dashboard_kpis.py 2026-10-18 2026-10-24 ZONAL"""
import sys
sys.path.insert(0, ".")
from config.database import get_connection
from backend.app.services import tta_dashboard as svc

d1, d2, scope = (sys.argv[1:4] + ["2026-10-18", "2026-10-24", "ZONAL"][len(sys.argv) - 1:])[:3]
conn = get_connection()
f = {"date_from": d1, "date_to": d2, "trip_scopes": [scope], "trip_scope": scope, "gps_target": 90.0}
app = svc.kpis(conn, f)["current"]

# Same rows as _LOAD_SQL: one per delivery; date filter on the leg's departure.
BASE = f"""FROM tta_trips t JOIN tta_trip_legs l ON l.i_trip_no = t.i_trip_no
           LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
           WHERE t.s_trip_scope = %s AND l.dt_trip_start >= %s
             AND l.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"""
SQL = {
    "trips": "COUNT(DISTINCT t.i_trip_no)",
    "deliveries": "COUNT(*)",
    # on time = status says 'on time'; late = says 'delay'; else sign of the delta
    "otd_pct": """ROUND(100 * AVG(CASE
                    WHEN LOWER(l.s_delivery_status) LIKE '%%on time%%' THEN 1
                    WHEN LOWER(l.s_delivery_status) LIKE '%%delay%%' THEN 0
                    WHEN l.i_delivery_delta_min IS NOT NULL THEN l.i_delivery_delta_min <= 0
                  END), 1)""",
    "avg_transit_hours": "ROUND(AVG(NULLIF(GREATEST(l.i_transit_time_min, 0), 0)) / 60, 1)",
    "avg_detention_hours": """ROUND(AVG(CASE WHEN l.dt_ata_out IS NULL AND l.i_detention_min = 0
                                  THEN NULL ELSE l.i_detention_min END) / 60, 1)""",
    "avg_plant_vivo_hours": "ROUND(AVG(l.i_plant_vivo_min) / 60, 1)",
    "total_km": "ROUND(SUM(l.d_distance_travelled_km), 0)",
    "avg_km_per_trip": "ROUND(AVG(l.d_distance_travelled_km), 1)",
    "avg_gps_uptime": "ROUND(AVG(l.d_uptime_pct), 1)",
    "gps_compliance_pct": "ROUND(100 * AVG(l.d_uptime_pct >= 90), 1)",
    "speed_violations": "SUM(l.i_speed_violation)",
    "avg_speed_kmph": """ROUND(AVG(CASE WHEN l.d_distance_travelled_km / (l.i_moving_time_min / 60)
                              BETWEEN 1.0000001 AND 110
                         THEN l.d_distance_travelled_km / (l.i_moving_time_min / 60) END), 1)""",
}
with conn.cursor() as cur:
    cur.execute("SELECT " + ", ".join(f"{v} AS {k}" for k, v in SQL.items()) + " " + BASE,
                (scope, d1, d2))
    sql = cur.fetchone()
    # One truck journey, km counted once: the longest cumulative distance of the trip.
    cur.execute(f"""SELECT ROUND(SUM(km), 0) AS km FROM (SELECT MAX(l.d_distance_travelled_km) km
                    {BASE} GROUP BY t.i_trip_no) x""", (scope, d1, d2))
    km_once = cur.fetchone()["km"]

bad = 0
print(f"{scope} {d1}..{d2}\n{'KPI':24}{'app':>12}{'SQL':>12}")
for k in SQL:
    a, s = app.get(k), sql[k]
    ok = (a is None and s is None) or (a is not None and s is not None and abs(float(a) - float(s)) <= 0.11)
    bad += not ok
    print(f"{k:24}{str(a):>12}{str(s):>12}  {'ok' if ok else 'DIFF'}")
print(f"\ntotal_km counting each trip once: {km_once} (app sums every delivery: {app.get('total_km')})")
assert bad == 0, f"{bad} KPI(s) differ"
