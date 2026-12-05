"""Check /tta/dashboard/timeseries and /group against the KPI block and plain SQL.
Usage: python scripts/kpi_checks/prove_dashboard_groups.py 2026-10-18 2026-10-24 ZONAL"""
import sys
sys.path.insert(0, ".")
from config.database import get_connection
from backend.app.services import tta_dashboard as svc

d1, d2, scope = (sys.argv[1:4] + ["2026-10-18", "2026-10-24", "ZONAL"][len(sys.argv) - 1:])[:3]
conn = get_connection()
f = {"date_from": d1, "date_to": d2, "trip_scopes": [scope], "trip_scope": scope, "gps_target": 90.0}
k = svc.kpis(conn, f)["current"]
print(f"{scope} {d1}..{d2}: {k['trips']} trips, {k['deliveries']} deliveries\n")

# 1. Do the pieces add up to the whole?
for name, rows in [("timeseries D", svc.timeseries(conn, f, "D")),
                   ("timeseries W", svc.timeseries(conn, f, "W")),
                   *[(f"group by {b}", svc.group_summary(conn, f, b))
                     for b in ("transporter", "destination", "consignee", "lane")]]:
    t = sum(r["trips"] for r in rows)
    d = sum(r["deliveries"] for r in rows)
    print(f"{name:22} sum trips {t:5} ({t - k['trips']:+d})   sum deliveries {d:5} ({d - k['deliveries']:+d})")

# 2. The biggest transporter's row, recomputed in SQL.
row = svc.group_summary(conn, f, "transporter")[0]
with conn.cursor() as cur:
    cur.execute("""
      SELECT COUNT(DISTINCT t.i_trip_no) trips, COUNT(*) deliveries,
        ROUND(100 * AVG(CASE WHEN LOWER(l.s_delivery_status) LIKE '%%on time%%' THEN 1
                             WHEN LOWER(l.s_delivery_status) LIKE '%%delay%%' THEN 0
                             WHEN l.i_delivery_delta_min IS NOT NULL THEN l.i_delivery_delta_min <= 0 END), 1) otd_pct,
        ROUND(AVG(NULLIF(GREATEST(l.i_transit_time_min, 0), 0)) / 60, 2) avg_transit_hours,
        ROUND(AVG(CASE WHEN l.dt_ata_out IS NULL AND l.i_detention_min = 0 THEN NULL
                       ELSE l.i_detention_min END) / 60, 2) avg_detention_hours,
        ROUND(SUM(l.i_speed_violation) / COUNT(l.i_speed_violation), 1) violations_per_trip
      FROM tta_trips t JOIN tta_trip_legs l ON l.i_trip_no = t.i_trip_no
      WHERE t.s_trip_scope = %s AND UPPER(TRIM(t.s_trans_name)) = UPPER(%s)
        AND l.dt_trip_start >= %s AND l.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)""",
                (scope, row["name"], d1, d2))
    sql = cur.fetchone()
print(f"\n{row['name']}\n{'field':22}{'app':>10}{'SQL':>10}")
bad = 0
for c, s in sql.items():
    a = row.get(c)
    ok = a is not None and s is not None and abs(float(a) - float(s)) <= 0.051
    bad += not ok
    print(f"{c:22}{str(a):>10}{str(s):>10}  {'ok' if ok else 'DIFF'}")
assert bad == 0, f"{bad} field(s) differ"
