"""ETL reconciliation: no record from eTrans is skipped without a trace.

Three parts:

1. RunRecon — attached to every run. Counts each record eTrans returned for
   the run's window, then checks which of them reached tta_trip_legs. Every
   record that did not is written to etl_missing_records with the reason, and
   one RECONCILE line goes to the log and the ETL event log.

2. reconcile_days — the daily check. Asks eTrans for whole departure days
   (the way compare_etrans.py does), counts records against the app, stores
   the result in etl_reconciliation and re-ingests whatever is missing. This
   also catches trips that closed after the late-close re-ask had moved on.

3. retry_missing — one-click replay of records on the missing list, from the
   record as it was received.
"""
import hashlib
import json
import logging
from datetime import date, datetime, timedelta

from config.settings import settings
from backend.app.services import etl_control
from backend.app.services.etl_log import log_event

logger = logging.getLogger(__name__)

SCOPES = ("ZONAL", "LOCAL")
NO_KEY_REASON = "no trip number from eTrans"


def _leg_key(rec: dict):
    from backend.app.services.tta_api_sync import leg_key
    return leg_key(rec)


def _departure(rec: dict):
    from backend.app.services.tta_ingestion import parse_dt
    return parse_dt(rec.get("dept_date")) or parse_dt(rec.get("booking_date"))


class RunRecon:
    """Counts one window's upstream records and checks them against the DB."""

    def __init__(self, scope: str):
        self.scope = scope
        self.raw = 0                 # records in the eTrans responses
        self.keyed: dict = {}        # (trip_no, seq) -> record
        self.unkeyed: list = []      # records with no usable trip number
        self.bad: list = []          # (key|None, record, reason, error): could not even be read

    def seen(self, records: list) -> None:
        """Every record of one eTrans response, before any filtering."""
        self.raw += len(records)
        for r in records:
            k = _leg_key(r)
            if k:
                self.keyed[k] = r
            else:
                self.unkeyed.append(r)

    def bad_record(self, rec: dict, reason: str, error: str) -> None:
        """A record eTrans returned that could not be read at all. Listed
        WITHOUT a trip key: it never went through the feed's normaliser, so a
        one-click retry would store it wrongly (a raw local record has no
        scope and would land as ZONAL). It needs fixing at eTrans first."""
        self.raw += 1
        self.bad.append((None, rec, reason, error))

    def finish(self, conn, failed: dict | None = None) -> dict:
        """Compare with tta_trip_legs, list what is missing. `failed` maps
        (trip_no, seq) -> (reason, error) as reported by the ingest.

        Never raises: a failure here must not fail a run whose data already
        loaded. It returns the counts with "error" set instead."""
        try:
            return self._finish(conn, failed or {})
        except Exception as e:  # noqa: BLE001
            logger.exception("Reconciliation of the %s run failed", self.scope)
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            return {"upstream_records": self.raw, "upstream_legs": len(self.keyed),
                    "upstream_trips": len({k[0] for k in self.keyed}), "duplicates": 0,
                    "stored_records": 0, "missing_records": 0, "missing_by_reason": {},
                    "error": f"reconciliation failed: {e}"[:300]}

    def _finish(self, conn, failed: dict) -> dict:
        keys = set(self.keyed)
        stored = stored_in_scope(conn, self.scope, keys)
        # A failed record is missing even when its leg exists: a failed update
        # of a leg stored earlier (a late-close edit that did not land).
        failed_here = {k for k in failed if k in keys}
        missing = (keys - stored) | failed_here
        rows = [(k, self.keyed[k], *failed.get(k, ("not stored", None))) for k in sorted(missing)]
        rows += [(None, r, NO_KEY_REASON, None) for r in self.unkeyed]
        rows += self.bad
        record_missing(conn, self.scope, rows)
        resolve_keys(conn, self.scope, stored - failed_here)
        by_reason: dict = {}
        for _, _, reason, _ in rows:
            by_reason[reason] = by_reason.get(reason, 0) + 1
        return {"upstream_records": self.raw,
                "upstream_legs": len(keys),
                "upstream_trips": len({k[0] for k in keys}),
                "duplicates": max(0, self.raw - len(keys) - len(self.unkeyed) - len(self.bad)),
                "stored_records": len(stored - failed_here),
                "missing_records": len(rows),
                "missing_by_reason": by_reason}


def stored_in_scope(conn, scope: str, keys) -> set:
    """The (trip_no, seq) of `keys` stored as legs OF THIS FEED. A number held
    by the other feed (a scope conflict) does not count as stored."""
    trip_nos = sorted({k[0] for k in keys})
    found: set = set()
    with conn.cursor() as cur:
        for i in range(0, len(trip_nos), 1000):
            chunk = trip_nos[i:i + 1000]
            cur.execute("SELECT i_trip_no, i_trip_seq FROM tta_trip_legs WHERE s_trip_scope = %s "
                        "AND i_trip_no IN (" + ",".join(["%s"] * len(chunk)) + ")", [scope] + chunk)
            found.update((int(r["i_trip_no"]), int(r["i_trip_seq"])) for r in cur.fetchall())
    return found & set(keys)


def merge_recon(total: dict | None, part: dict | None) -> dict | None:
    """Sum per-chunk reconciliations (backfills reconcile chunk by chunk)."""
    if not part:
        return total
    if not total:
        return {**part, "missing_by_reason": dict(part.get("missing_by_reason") or {})}
    out = dict(total)
    for k in ("upstream_records", "upstream_legs", "upstream_trips", "duplicates",
              "stored_records", "missing_records"):
        out[k] = out.get(k, 0) + part.get(k, 0)
    for r, n in (part.get("missing_by_reason") or {}).items():
        out["missing_by_reason"][r] = out["missing_by_reason"].get(r, 0) + n
    if part.get("error"):
        out["error"] = part["error"]
    return out


def log_run_recon(scope: str, window_start, window_end, rec: dict) -> None:
    """The validation line for one run, in the app log and the ETL event log."""
    ok = rec["missing_records"] == 0
    reasons = ", ".join(f"{n} {r}" for r, n in rec["missing_by_reason"].items())
    logger.log(logging.INFO if ok else logging.WARNING,
               "RECONCILE %s %s .. %s: eTrans %d records (%d deliveries, %d trips) | stored %d | "
               "missing %d%s | %s", scope, window_start, window_end, rec["upstream_records"],
               rec["upstream_legs"], rec["upstream_trips"], rec["stored_records"],
               rec["missing_records"], f" ({reasons})" if reasons else "",
               "MATCH" if ok else "MISMATCH")
    log_event("reconcile", status="match" if ok else "mismatch", detail=scope,
              window_start=str(window_start), window_end=str(window_end), **{
                  k: rec[k] for k in ("upstream_records", "upstream_legs", "upstream_trips",
                                      "stored_records", "missing_records", "missing_by_reason")})


# ------------------------------------------------------------------ #
# Missing-records list
# ------------------------------------------------------------------ #

def _key_str(key, rec) -> str:
    if key:
        return f"{key[0]}-{key[1]}"
    blob = json.dumps(rec, sort_keys=True, default=str).encode()
    return "nokey:" + hashlib.sha1(blob).hexdigest()


def record_missing(conn, scope: str, rows: list) -> None:
    """rows: (key|None, record, reason, error). Re-seen rows count an attempt
    and re-open if they had been resolved."""
    if not rows:
        return
    with conn.cursor() as cur:
        for key, rec, reason, error in rows:
            cur.execute(
                """INSERT INTO etl_missing_records
                       (s_trip_scope, s_key, i_trip_no, i_trip_seq, dt_departure, s_reason, s_error, j_record)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                   ON DUPLICATE KEY UPDATE s_reason = VALUES(s_reason), s_error = VALUES(s_error),
                       j_record = VALUES(j_record), i_attempts = i_attempts + 1,
                       dt_last_seen = NOW(), dt_resolved = NULL, s_resolution = NULL""",
                (scope, _key_str(key, rec), key[0] if key else None, key[1] if key else None,
                 _departure(rec), reason[:60], (error or "")[:2000] or None,
                 json.dumps(rec, default=str)))
    conn.commit()


def resolve_keys(conn, scope: str, keys) -> int:
    """Close the open missing records of these (trip_no, seq), which a run or
    retry just stored, under the same feed."""
    keys = sorted(keys)
    n = 0
    with conn.cursor() as cur:
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            n += cur.execute(
                "UPDATE etl_missing_records m JOIN tta_trip_legs l "
                "ON l.i_trip_no = m.i_trip_no AND l.i_trip_seq = m.i_trip_seq "
                "AND l.s_trip_scope = m.s_trip_scope "
                "SET m.dt_resolved = NOW(), m.s_resolution = 'stored' "
                "WHERE m.dt_resolved IS NULL AND m.s_trip_scope = %s AND (m.i_trip_no, m.i_trip_seq) IN ("
                + ",".join(["(%s,%s)"] * len(chunk)) + ")",
                [scope] + [v for k in chunk for v in k]) or 0
    conn.commit()
    return n


def list_missing(conn, scope: str | None = None, status: str = "open", limit: int = 500) -> list:
    where, args = [], []
    if scope:
        where.append("s_trip_scope = %s")
        args.append(scope)
    if status == "open":
        where.append("dt_resolved IS NULL")
    elif status == "resolved":
        where.append("dt_resolved IS NOT NULL")
    sql = ("SELECT id, s_trip_scope, s_key, i_trip_no, i_trip_seq, dt_departure, s_reason, s_error, "
           "i_attempts, dt_first_seen, dt_last_seen, dt_resolved, s_resolution FROM etl_missing_records"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY dt_last_seen DESC LIMIT %s")
    with conn.cursor() as cur:
        cur.execute(sql, args + [int(limit)])
        return cur.fetchall()


# ------------------------------------------------------------------ #
# Re-ingest (shared by the daily check and one-click retry)
# ------------------------------------------------------------------ #

def ingest_records(conn, scope: str, records: list) -> dict:
    """Fetch GPS for and ingest these records, in the feed's own batches.
    Returns {"ingested": n, "failed": {key: (reason, error)}}."""
    from backend.app.services.tta_api_sync import _build_batch, _new_totals, ingest_and_derive
    from backend.app.services.tta_local_sync import _build_local_batch
    build = _build_batch if scope == "ZONAL" else _build_local_batch
    totals = _new_totals()
    size = max(1, settings.TMS_GPS_BATCH_SIZE)
    for i in range(0, len(records), size):
        blocks, _gps_failed = build(records[i:i + size])
        ingest_and_derive(conn, blocks, totals)
        etl_control.checkpoint()
    return {"ingested": totals["trips_upserted"], "failed": totals.get("failed_keys", {})}


def retry_missing(conn, ids: list | None = None, scope: str | None = None) -> dict:
    """Replay open missing records from the record as received."""
    where, args = ["dt_resolved IS NULL", "i_trip_no IS NOT NULL"], []
    if ids:
        where.append("id IN (" + ",".join(["%s"] * len(ids)) + ")")
        args += [int(i) for i in ids]
    if scope:
        where.append("s_trip_scope = %s")
        args.append(scope)
    with conn.cursor() as cur:
        cur.execute("SELECT id, s_trip_scope, i_trip_no, i_trip_seq, j_record FROM etl_missing_records WHERE "
                    + " AND ".join(where), args)
        rows = cur.fetchall()
    out = {"attempted": len(rows), "stored": 0, "still_missing": 0}
    for sc in SCOPES:
        mine = [r for r in rows if r["s_trip_scope"] == sc]
        if not mine:
            continue
        recs = [json.loads(r["j_record"]) if isinstance(r["j_record"], str) else r["j_record"] for r in mine]
        keys = [(int(r["i_trip_no"]), int(r["i_trip_seq"])) for r in mine]
        res = ingest_records(conn, sc, recs)
        failed = {k: v for k, v in res["failed"].items() if k in set(keys)}
        out["stored"] += resolve_keys(conn, sc, [k for k in keys if k not in failed])
        # Still open after the retry: count the attempt, with the new error.
        still = [(k, rec) for k, rec in zip(keys, recs) if k in failed]
        record_missing(conn, sc, [(k, rec, *failed[k]) for k, rec in still])
    out["still_missing"] = out["attempted"] - out["stored"]
    logger.info("Missing-record retry: %s", out)
    log_event("reconcile", status="retry", detail=scope or "ALL", **out)
    return out


# ------------------------------------------------------------------ #
# Daily check against eTrans
# ------------------------------------------------------------------ #

def _fetch_day(conn, scope: str, day: date, recon: RunRecon) -> None:
    start = datetime.combine(day, datetime.min.time())
    if scope == "ZONAL":
        from backend.app.services.tta_api_sync import _collect_trips
        from backend.app.services.tta_sync_config import effective_entity_ids, get_sync_config
        _collect_trips(start, start, effective_entity_ids(get_sync_config(conn)), sink=recon)
    else:
        from backend.app.services.tta_local_sync import _collect_local_trips
        _collect_local_trips(start, start + timedelta(days=1), sink=recon)


def _app_legs(conn, scope: str, day: date) -> set:
    """Stored deliveries departing that day, by the DELIVERY's own departure —
    the day eTrans files the record under and the day every dashboard counts it
    on. The trip header's departure is one delivery's (the last stored), so a
    trip whose drops left on two days showed its other drops as 'extra'."""
    start = datetime.combine(day, datetime.min.time())
    with conn.cursor() as cur:
        cur.execute("""SELECT l.i_trip_no, l.i_trip_seq FROM tta_trip_legs l
                       JOIN tta_trips t ON t.i_trip_no = l.i_trip_no
                       WHERE t.s_trip_scope = %s AND l.dt_trip_start >= %s
                         AND l.dt_trip_start < %s + INTERVAL 1 DAY""", (scope, start, start))
        return {(int(r["i_trip_no"]), int(r["i_trip_seq"])) for r in cur.fetchall()}


def reconcile_day(conn, scope: str, day: date, replay: bool = True) -> dict:
    etl_control.progress(checking=scope, phase=f"checking {scope} {day} against eTrans")
    recon = RunRecon(scope)
    try:
        _fetch_day(conn, scope, day, recon)
        keys = set(recon.keyed)
        missing = keys - stored_in_scope(conn, scope, keys)
        replayed, failed = 0, {}
        if missing and replay:
            res = ingest_records(conn, scope, [recon.keyed[k] for k in missing])
            failed = res["failed"]
            still = (keys - stored_in_scope(conn, scope, keys)) | (set(failed) & keys)
            replayed = len(missing - still)
            resolve_keys(conn, scope, missing - still)
            missing = still
        extra = _app_legs(conn, scope, day) - keys
        record_missing(conn, scope, [(k, recon.keyed[k], *failed.get(k, ("missing at daily check", None)))
                                     for k in sorted(missing)]
                       + [(None, r, NO_KEY_REASON, None) for r in recon.unkeyed] + recon.bad)
        resolve_keys(conn, scope, keys - missing)
        n_missing = len(missing) + len(recon.unkeyed) + len(recon.bad)
        row = {"upstream_records": recon.raw, "upstream_legs": len(keys),
               "upstream_trips": len({k[0] for k in keys}), "app_legs": len(keys) - len(missing),
               "missing": n_missing, "extra": len(extra), "replayed": replayed,
               # Extra counts too: the day's count must equal eTrans's, both ways.
               "status": "match" if n_missing == 0 and not extra else "mismatch", "error": None,
               "missing_keys": sorted(f"{a}-{b}" for a, b in missing)[:200],
               "extra_keys": sorted(f"{a}-{b}" for a, b in extra)[:200]}
    except etl_control.StopRequested:
        raise
    except Exception as e:  # noqa: BLE001 — one bad day must not end the check
        logger.exception("Reconcile %s %s failed", scope, day)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001 — dead connection: the outer handler reports it
            raise e from None
        row = {"upstream_records": recon.raw, "upstream_legs": len(recon.keyed),
               "upstream_trips": len({k[0] for k in recon.keyed}), "app_legs": 0, "missing": 0,
               "extra": 0, "replayed": 0, "status": "error", "error": str(e)[:1000],
               "missing_keys": [], "extra_keys": []}
    _save_day(conn, scope, day, row)
    logger.log(logging.INFO if row["status"] == "match" else logging.WARNING,
               "RECONCILE %s day %s: eTrans %d records (%d deliveries, %d trips) | app %d | "
               "missing %d | extra %d | replayed %d | %s", scope, day, row["upstream_records"],
               row["upstream_legs"], row["upstream_trips"], row["app_legs"], row["missing"],
               row["extra"], row["replayed"], row["status"].upper())
    log_event("reconcile", status=row["status"], detail=f"{scope} {day}",
              **{k: row[k] for k in ("upstream_records", "upstream_legs", "upstream_trips",
                                     "app_legs", "missing", "extra", "replayed")},
              error=row["error"])
    return {"day": day.isoformat(), **row}


def _save_day(conn, scope: str, day: date, r: dict) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """REPLACE INTO etl_reconciliation
                   (s_trip_scope, d_day, i_upstream_records, i_upstream_legs, i_upstream_trips, i_app_legs,
                    i_missing, i_extra, i_replayed, s_status, s_error, j_missing, j_extra, dt_checked)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())""",
            (scope, day, r["upstream_records"], r["upstream_legs"], r["upstream_trips"], r["app_legs"],
             r["missing"], r["extra"], r["replayed"], r["status"], r["error"],
             json.dumps(r["missing_keys"]), json.dumps(r["extra_keys"])))
    conn.commit()


def check_days(conn, scope: str, days: int | None = None,
               first: date | None = None, last: date | None = None) -> list[date]:
    """Departure days to check: yesterday back `days` (RECONCILE_DAYS), never
    before the feed's first stored departure (a fresh install is the history
    load's job, not this one's)."""
    from backend.app.services.tta_api_sync import recheck_start
    last = last or (date.today() - timedelta(days=1))
    first = first or (last - timedelta(days=(days or settings.RECONCILE_DAYS) - 1))
    floor = recheck_start(conn, scope, datetime.combine(first, datetime.min.time()))
    if floor is None:
        return []
    first = max(first, floor.date())
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def run_reconcile(scopes=SCOPES, days: int | None = None, first: date | None = None,
                  last: date | None = None, trigger: str = "manual", replay: bool = True) -> dict:
    """Check departure days against eTrans for each feed. Holds the sync lock
    for the whole check, so syncs skip meanwhile and catch up after."""
    from config.database import get_connection
    from backend.app.services.tta_api_sync import _sync_lock
    if not _sync_lock.acquire(blocking=False):
        return {"status": "already_running"}
    conn = None
    out = {"status": "ok", "trigger": trigger, "days": []}
    etl_control.begin(scopes[0] if len(scopes) == 1 else "ALL", "reconcile", trigger)
    try:
        conn = get_connection(read_timeout=3600, write_timeout=3600)
        for scope in scopes:
            for day in check_days(conn, scope, days, first, last):
                etl_control.checkpoint()
                out["days"].append({"scope": scope, **reconcile_day(conn, scope, day, replay)})
        bad = [d for d in out["days"] if d["status"] != "match"]
        out["status"] = "ok" if not bad else "mismatch"
    except etl_control.StopRequested as s:
        out["status"] = "stopped"
        out["force"] = s.force
    except Exception as e:  # noqa: BLE001
        logger.exception("Reconcile failed")
        out.update(status="error", error=str(e))
    finally:
        etl_control.end()
        if conn is not None:
            conn.close()
        _sync_lock.release()
    out["summary"] = {"days": len(out["days"]),
                      "matched": sum(d["status"] == "match" for d in out["days"]),
                      "mismatched": sum(d["status"] == "mismatch" for d in out["days"]),
                      "errors": sum(d["status"] == "error" for d in out["days"]),
                      "replayed": sum(d.get("replayed", 0) for d in out["days"])}
    logger.info("Reconcile %s: %s", out["status"], out["summary"])
    return out


def recent_days(conn, scope: str | None = None, days: int = 30) -> list:
    where, args = ["d_day >= CURDATE() - INTERVAL %s DAY"], [int(days)]
    if scope:
        where.append("s_trip_scope = %s")
        args.append(scope)
    with conn.cursor() as cur:
        cur.execute("SELECT s_trip_scope, d_day, i_upstream_records, i_upstream_legs, i_upstream_trips, "
                    "i_app_legs, i_missing, i_extra, i_replayed, s_status, s_error, j_missing, j_extra, "
                    "dt_checked FROM etl_reconciliation WHERE " + " AND ".join(where)
                    + " ORDER BY d_day DESC, s_trip_scope", args)
        return cur.fetchall()
