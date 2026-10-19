"""Mirror the LOCAL feed's trips into `trips` (trip_scope = 'LOCAL').

Until 2026-10-04 only ZONAL trips were mirrored (tta_ingestion), because `trips`
had no scope column. This copies the local trips already in tta_trips through
the same function the sync uses (_sync_legacy_trip), so a backfilled trip is
identical to one the sync would write. Idempotent: an upsert on
dispatch_entry_no. Stored summaries are ZONAL-only, so no summary changes.

    python scripts/backfill_local_trips.py            # dry run: counts only
    python scripts/backfill_local_trips.py --apply    # write, committing per batch
"""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from config.database import get_connection  # noqa: E402
from backend.app.services.tta_ingestion import _sync_legacy_trip  # noqa: E402

BATCH = 500


def main(apply: bool) -> None:
    conn = get_connection()
    with conn.cursor() as cur:
        cur.execute("""
            SELECT t.*, m.d_distance_travelled_km, m.dt_ata_out, m.s_material_desc, m.i_trip_seq
            FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
            WHERE t.s_trip_scope = 'LOCAL' ORDER BY t.i_trip_no""")
        rows = cur.fetchall()
        cur.execute("SELECT COUNT(*) AS n FROM trips WHERE trip_scope = 'LOCAL'")
        before = cur.fetchone()["n"]
    print(f"local trips in tta_trips: {len(rows)}; already in trips: {before}")
    if not apply:
        print("dry run — pass --apply to write")
        return
    done = 0
    with conn.cursor() as cur:
        for r in rows:
            metrics = {k: r.get(k) for k in ("d_distance_travelled_km", "dt_ata_out",
                                             "s_material_desc", "i_trip_seq")}
            _sync_legacy_trip(cur, r, metrics)
            done += 1
            if done % BATCH == 0:
                conn.commit()
                print(f"  {done}/{len(rows)}")
    conn.commit()
    with conn.cursor() as cur:
        cur.execute("SELECT trip_scope, COUNT(*) AS n FROM trips GROUP BY trip_scope")
        print("trips by scope now:", cur.fetchall())


if __name__ == "__main__":
    main("--apply" in sys.argv)
