"""
Database lifecycle for scale (~2500-3000 TTA trips/day, per-vehicle GPS).

Three jobs, runnable from the API or Windows Task Scheduler:

1. BACKUP  — mysqldump of smart_truck -> backups/smart_truck_<ts>.sql.gz,
             keeps the newest BACKUP_KEEP files (rotation).
2. PURGE   — GPS pings outside the GPS_RETENTION_DAYS window are archived
             to backups/archive/gps_<ts>.jsonl.gz FIRST, then deleted in
             batches (never blocks the DB). Trip rows stay forever (they're
             small); only the heavy pings rotate out.
             GPS_RETENTION_MODE picks how "old" is measured — trip_end
             (default, keeps each trip's trail whole) or ping.
             GUARDED: pings are never deleted for a trip that has not been
             through geofence derivation yet. See FENCE_GUARD below.
3. RECLAIM — on demand only. Purging frees pages INSIDE the tablespace but
             never shrinks tta_trip_gps.ibd, so DELETE returns no disk to the
             OS. This rebuilds the table (OPTIMIZE TABLE) to hand space back.
             Deliberately not part of `daily`: the rebuild needs free disk >=
             the table size and must not fire unattended on a tight volume.
4. STATUS  — table sizes, row counts, oldest/newest data, backup list.

Schedule daily (Windows Task Scheduler):
    schtasks /Create /SC DAILY /ST 02:00 /TN SmartTruckMaintenance ^
      /TR "python -m backend.app.services.db_maintenance daily"
"""

import gzip
import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from config.settings import settings

logger = logging.getLogger(__name__)

PURGE_BATCH = 20_000
RETENTION_MODES = ("trip_end", "ping")

# ---------------------------------------------------------------------------
# THE FENCE GUARD
#
# Ping-derived metrics have exactly ONE chance to be computed: while the pings
# exist. This table already learned that lesson the expensive way — stop-event
# extraction ran once on 2026-07-30, the purge kept running on its own
# schedule, and 4,258 trips lost their evidence permanently with zero of the
# 15,192 recorded stop events still having source pings behind them.
#
# So the purge now refuses to delete a trip's pings until geofence derivation
# has SEEN that trip. Note what the guard checks: the mere existence of a
# tta_trip_fence_metrics row, not a non-null metric. Derivation writes a row
# for every trip it processes, including the ones it cannot answer
# (s_status = 'no_fence' / 'no_gps'). Requiring a VALUE instead would let a
# trip whose node has no fence block its own pings forever, and the disk would
# fill — trading a data-loss bug for an outage.
#
# If derivation is broken or behind, this backs pings up rather than losing
# them. maintenance_status() surfaces `trips_blocked_from_purge` so that shows
# up as a number to act on, and --ignore-fence-guard is the deliberate
# override for an operator who has decided to take the loss.
# ---------------------------------------------------------------------------
#
# The same holds for the other two ping-derived tables — stop events
# (gps_stop_extract_log marks a trip as seen, even with zero stops) and the
# route trace (tta_trip_route) — so the guard requires those three. Since
# 2026-10-20 it also requires gps_trip_summary: the per-trip GPS facts every
# GPS KPI is built from (gps_trip_facts), so a purge can never shrink a KPI.
FENCE_GUARD_SQL = ("(EXISTS (SELECT 1 FROM tta_trip_fence_metrics fm "
                   "WHERE fm.i_trip_no = {alias}.i_trip_no) "
                   "AND EXISTS (SELECT 1 FROM gps_stop_extract_log sl "
                   "WHERE sl.i_trip_no = {alias}.i_trip_no) "
                   "AND EXISTS (SELECT 1 FROM tta_trip_route tr "
                   "WHERE tr.i_trip_no = {alias}.i_trip_no) "
                   "AND EXISTS (SELECT 1 FROM gps_trip_summary gs "
                   "WHERE gs.i_trip_no = {alias}.i_trip_no))")

# OPTIMIZE TABLE writes a complete second copy of the table, and the rebuild also
# burns undo, redo and binlog on top of that. `free >= size` is therefore the
# WRONG threshold - it green-lit a rebuild with 326 MB of slack on 2026-08-26.
# Require real headroom instead.
RECLAIM_HEADROOM = float(os.getenv("RECLAIM_HEADROOM", "1.3"))


def _backup_dir() -> Path:
    d = Path(settings.BACKUP_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _archive_dir() -> Path:
    d = _backup_dir() / "archive"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ============================================
# 1. BACKUP (mysqldump + gzip + rotation)
# ============================================

# \r?: mysqldump.exe on Windows writes CRLF (an export of the dev DB lost the
# comma after trip_key, 2026-10-22).
_GENERATED = re.compile(rb"^  `(\w+)` (.+?) GENERATED ALWAYS AS (\(.*\)) (STORED|VIRTUAL)(.*?)(,?)(\r?\n)$")


def mysql_compat(lines):
    r"""Make the image's mysqldump output restorable with the MySQL 8 client.

    The image's mysqldump is MariaDB's (Debian default-mysql-client). Two of its
    habits break a restore into MySQL 8 (found 2026-10-21):
      - line 1 "/*M!999999\- enable the sandbox mode */" aborts the mysql client;
      - it writes VALUES for generated columns (trips.trip_key), which MySQL
        refuses (ERROR 3105).
    So: drop the sandbox line, declare stored generated columns as plain columns
    while the data loads, and turn them back into generated columns at the end
    (MySQL recomputes the values).
    """
    table, restore = None, []
    for i, line in enumerate(lines):
        if i == 0 and line.startswith(b"/*M!999999"):
            continue
        if line.startswith(b"/*!50013 DEFINER="):
            continue   # views then belong to whoever restores (no SET_USER_ID needed)
        if line.startswith(b"CREATE TABLE `"):
            table = line.split(b"`")[1]
        m = _GENERATED.match(line)
        if m:
            col, typ, expr, kind, rest, comma, eol = m.groups()
            if kind != b"STORED":
                raise RuntimeError(f"backup: VIRTUAL column {table}.{col} is not handled")
            restore.append(b"ALTER TABLE `%s` MODIFY `%s` %s GENERATED ALWAYS AS %s STORED%s;\n"
                           % (table, col, typ, expr, rest))
            line = b"  `%s` %s DEFAULT NULL%s%s" % (col, typ, comma, eol)
        yield line
    if restore:
        yield b"\n-- generated columns, loaded as plain columns above\n"
        yield from restore


def run_backup() -> dict:
    """mysqldump the database, gzipped, keeping the newest BACKUP_KEEP.

    BACKUP_EXCLUDE_TABLES (default tta_trip_gps) are left out: raw pings are
    the bulk of the database, every KPI built from them lives in the gps_trip_*
    fact tables, and the pings themselves are archived on purge and can be
    re-fetched from eTrans. Set it empty to back them up too.
    """
    import os
    import shutil
    exe = Path(settings.MYSQL_BIN_DIR) / "mysqldump.exe"
    dump_exe = str(exe) if exe.exists() else shutil.which("mysqldump")
    if not dump_exe:
        raise RuntimeError("mysqldump not found (install default-mysql-client in the image, "
                           "or set MYSQL_BIN_DIR)")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = _backup_dir() / f"smart_truck_{ts}.sql.gz"

    excluded = [t.strip() for t in os.getenv("BACKUP_EXCLUDE_TABLES", "tta_trip_gps").split(",") if t.strip()]
    # Password via MYSQL_PWD, not -p: a command-line password shows in `ps`.
    base = [dump_exe, f"-h{settings.DB_HOST}", f"-P{settings.DB_PORT}", f"-u{settings.DB_USER}",
            "--single-transaction", "--quick", "--no-tablespaces"]
    passes = [
        # Excluded tables: structure only, written FIRST - the view
        # v_fence_metrics_stale references tta_trip_gps, so a restore without
        # the table fails (found 2026-10-21).
        *([base + ["--no-data", settings.DB_NAME, *excluded]] if excluded else []),
        base + ["--routines", *[f"--ignore-table={settings.DB_NAME}.{t}" for t in excluded],
                settings.DB_NAME],
    ]
    logger.info("Backing up %s -> %s (excluding %s)", settings.DB_NAME, out_path.name, excluded)

    env = {**os.environ, "MYSQL_PWD": settings.DB_PASSWORD}
    with gzip.open(out_path, "wb") as gz:
        for cmd in passes:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            assert proc.stdout is not None
            gz.writelines(mysql_compat(proc.stdout))
            _, err = proc.communicate()
            if proc.returncode != 0:
                break
    if proc.returncode != 0:
        out_path.unlink(missing_ok=True)
        raise RuntimeError(f"mysqldump failed: {err.decode(errors='replace')[:400]}")

    # rotation
    backups = sorted(_backup_dir().glob("smart_truck_*.sql.gz"),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    removed = []
    for old in backups[settings.BACKUP_KEEP:]:
        old.unlink()
        removed.append(old.name)

    # GPS archives written by the purge: keep GPS_ARCHIVE_KEEP_DAYS (they
    # otherwise grow forever on the same disk as MySQL).
    keep_days = int(os.getenv("GPS_ARCHIVE_KEEP_DAYS", "90"))
    cutoff = datetime.now().timestamp() - keep_days * 86400
    for old in _archive_dir().glob("gps_*.jsonl.gz"):
        if old.stat().st_mtime < cutoff:
            old.unlink()
            removed.append(old.name)

    return {
        "status": "ok",
        "backup_file": out_path.name,
        "size_mb": round(out_path.stat().st_size / 1e6, 2),
        "kept": min(len(backups), settings.BACKUP_KEEP),
        "excluded_tables": excluded,
        "rotated_out": removed,
    }


def record_maintenance(key: str, result: dict) -> None:
    """Save a scheduled job's outcome (maint_last_purge / maint_last_backup)
    for the /health/data status page."""
    import json as _json
    from config.database import get_connection as _gc
    conn = _gc()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO app_settings (s_key, s_value) VALUES (%s, %s) "
                        "ON DUPLICATE KEY UPDATE s_value=VALUES(s_value)",
                        (key, _json.dumps({"at": datetime.now().isoformat(timespec="seconds"),
                                           **{k: v for k, v in result.items()
                                              if isinstance(v, (str, int, float, bool, type(None)))}})))
        conn.commit()
    finally:
        conn.close()


# ============================================
# 2. PURGE (archive old GPS -> delete)
# ============================================

def run_gps_purge(conn, retention_days: int | None = None, dry_run: bool = False,
                  mode: str | None = None, ignore_fence_guard: bool = False) -> dict:
    """Archive + delete GPS pings outside the retention window.

    `mode` (default settings.GPS_RETENTION_MODE) decides how "old" is measured:
      trip_end — by the parent trip's end date. Pings are purged a whole trip at
                 a time, so every surviving trip keeps a COMPLETE trail. A
                 long-running trip is never half-deleted.
      ping     — by the ping's own dt_message. Reclaims a little more, but
                 truncates the start of trips that are still recent.
    """
    days = int(retention_days or settings.GPS_RETENTION_DAYS)
    mode = (mode or settings.GPS_RETENTION_MODE).strip().lower()
    if mode not in RETENTION_MODES:
        raise ValueError(f"mode must be one of {RETENTION_MODES}, got {mode!r}")
    if mode == "ping":
        return _purge_by_ping_age(conn, days, dry_run, ignore_fence_guard)
    return _purge_by_trip_end(conn, days, dry_run, ignore_fence_guard)


def _purge_by_trip_end(conn, days: int, dry_run: bool,
                       ignore_fence_guard: bool = False) -> dict:
    guard = "" if ignore_fence_guard else "AND " + FENCE_GUARD_SQL.format(alias="t")
    with conn.cursor() as cur:
        cur.execute(
            """SELECT t.i_trip_no
               FROM tta_trips t
               WHERE COALESCE(t.dt_trip_end, t.dt_trip_ata, t.dt_trip_start)
                     < NOW() - INTERVAL %s DAY
                 AND EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)
                 {}""".format(guard),
            (days,),
        )
        trip_nos = [r["i_trip_no"] for r in cur.fetchall()]

        # Count what the guard is holding back, so a stalled derivation shows
        # up as a number in the purge result rather than as silent growth.
        blocked = 0
        if not ignore_fence_guard:
            cur.execute(
                """SELECT COUNT(*) AS c
                   FROM tta_trips t
                   WHERE COALESCE(t.dt_trip_end, t.dt_trip_ata, t.dt_trip_start)
                         < NOW() - INTERVAL %s DAY
                     AND EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)
                     AND NOT {}""".format(FENCE_GUARD_SQL.format(alias="t")),
                (days,),
            )
            blocked = cur.fetchone()["c"]
            if blocked:
                logger.warning(
                    "Fence guard is holding pings for %d eligible trip(s) that have "
                    "not been through geofence derivation. Run "
                    "POST /api/v1/geofences/recompute or "
                    "scripts/backfill_fence_metrics.py; pings will keep accumulating "
                    "until they are processed.", blocked)

    if not trip_nos:
        return {"status": "ok", "mode": "trip_end", "retention_days": days,
                "trips_purged": 0, "pings_archived": 0,
                "trips_blocked_by_fence_guard": blocked, "dry_run": dry_run}
    if dry_run:
        with conn.cursor() as cur:
            ph = ",".join(["%s"] * len(trip_nos))
            cur.execute(f"SELECT COUNT(*) AS c FROM tta_trip_gps WHERE i_trip_no IN ({ph})", trip_nos)
            n = cur.fetchone()["c"]
        return {"status": "ok", "mode": "trip_end", "retention_days": days,
                "trips_purged": len(trip_nos), "pings_archived": n,
                "trips_blocked_by_fence_guard": blocked, "dry_run": True}

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    archive_path = _archive_dir() / f"gps_{ts}.jsonl.gz"
    archived = 0

    with gzip.open(archive_path, "wt", encoding="utf-8") as gz:
        for trip_no in trip_nos:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM tta_trip_gps WHERE i_trip_no = %s ORDER BY dt_message", (trip_no,))
                for row in cur.fetchall():
                    gz.write(json.dumps(row, default=str) + "\n")
                    archived += 1
            # batched delete so the table never locks long
            while True:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM tta_trip_gps WHERE i_trip_no = %s LIMIT %s",
                                (trip_no, PURGE_BATCH))
                    deleted = cur.rowcount
                conn.commit()
                if deleted < PURGE_BATCH:
                    break

    logger.info("Purged GPS for %d trips (%d pings) -> %s", len(trip_nos), archived, archive_path.name)
    return {
        "status": "ok", "mode": "trip_end", "retention_days": days,
        "trips_purged": len(trip_nos), "pings_archived": archived,
        "trips_blocked_by_fence_guard": blocked,
        "archive_file": archive_path.name, "dry_run": False,
    }


def _purge_by_ping_age(conn, days: int, dry_run: bool,
                       ignore_fence_guard: bool = False) -> dict:
    """Retention measured on the ping itself, not its trip.

    Streams in id-keyset batches: a single SELECT of the whole cutoff set would
    be millions of rows in one fetchall(), which is precisely the kind of
    unbounded materialisation that got this table into trouble.
    """
    # Same guard as trip_end mode, expressed per ping. tta_trip_fence_metrics
    # is keyed on i_trip_no so this is an index lookup, not a scan.
    guard = "" if ignore_fence_guard else "AND " + FENCE_GUARD_SQL.format(alias="tta_trip_gps")
    with conn.cursor() as cur:
        # Pin the cutoff once — NOW() drifting between batches would make the
        # boundary move under us and the run non-reproducible.
        cur.execute("SELECT NOW() - INTERVAL %s DAY AS cutoff", (days,))
        cutoff = cur.fetchone()["cutoff"]
        cur.execute(
            "SELECT COUNT(*) AS c FROM tta_trip_gps WHERE dt_message < %s {}".format(guard),
            (cutoff,))
        total = cur.fetchone()["c"]

        blocked = 0
        if not ignore_fence_guard:
            cur.execute(
                """SELECT COUNT(DISTINCT i_trip_no) AS c FROM tta_trip_gps
                   WHERE dt_message < %s AND NOT {}""".format(
                       FENCE_GUARD_SQL.format(alias="tta_trip_gps")),
                (cutoff,))
            blocked = cur.fetchone()["c"]
            if blocked:
                logger.warning(
                    "Fence guard is holding pings for %d trip(s) not yet through "
                    "geofence derivation.", blocked)

    if not total:
        return {"status": "ok", "mode": "ping", "retention_days": days,
                "cutoff": str(cutoff), "pings_archived": 0,
                "trips_blocked_by_fence_guard": blocked, "dry_run": dry_run}
    if dry_run:
        return {"status": "ok", "mode": "ping", "retention_days": days,
                "cutoff": str(cutoff), "pings_archived": total,
                "trips_blocked_by_fence_guard": blocked, "dry_run": True}

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    archive_path = _archive_dir() / f"gps_{ts}.jsonl.gz"
    archived, last_id = 0, 0

    with gzip.open(archive_path, "wt", encoding="utf-8") as gz:
        while True:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT * FROM tta_trip_gps
                       WHERE dt_message < %s AND id > %s {}
                       ORDER BY id LIMIT %s""".format(guard),
                    (cutoff, last_id, PURGE_BATCH),
                )
                rows = cur.fetchall()
            if not rows:
                break
            for row in rows:
                gz.write(json.dumps(row, default=str) + "\n")
            ids = [r["id"] for r in rows]
            last_id = ids[-1]
            archived += len(rows)
            with conn.cursor() as cur:
                ph = ",".join(["%s"] * len(ids))
                cur.execute(f"DELETE FROM tta_trip_gps WHERE id IN ({ph})", ids)
            conn.commit()

    logger.info("Purged %d pings older than %s -> %s", archived, cutoff, archive_path.name)
    return {"status": "ok", "mode": "ping", "retention_days": days,
            "cutoff": str(cutoff), "pings_archived": archived,
            "trips_blocked_by_fence_guard": blocked,
            "archive_file": archive_path.name, "dry_run": False}


# ============================================
# 2b. RECLAIM (return freed pages to the filesystem)
# ============================================

def _free_mb(path: str) -> float | None:
    """Free MB on the volume holding `path`, or None if it can't be determined.

    MySQL's datadir is ACL-protected (stat'ing it raises PermissionError for a
    normal user), but free space is a property of the VOLUME, so walking up to
    the drive root gives the same answer and is readable. Without this the
    reclaim pre-flight silently degrades to "unknown" and stops guarding exactly
    when it matters.
    """
    seen = set()
    probe = Path(path)
    while True:
        key = str(probe)
        if key in seen:
            return None
        seen.add(key)
        try:
            return shutil.disk_usage(key).free / 1048576
        except OSError:
            if probe.parent == probe:      # reached the drive root
                return None
            probe = probe.parent


def run_gps_reclaim(conn, force: bool = False, dry_run: bool = False) -> dict:
    """Shrink tta_trip_gps.ibd on disk. ON DEMAND ONLY — never scheduled.

    A purge frees pages *inside* the tablespace; InnoDB keeps them for that
    table's own reuse and the .ibd file never shrinks, so DELETE alone returns
    zero bytes to the OS. Only a rebuild (OPTIMIZE TABLE, which InnoDB executes
    as ALTER TABLE ... FORCE) hands space back.

    The rebuild writes a COMPLETE second copy before swapping, so it needs free
    disk >= the current table size. Running it unattended on a tight disk risks
    ENOSPC midway through the only copy of the data — which is exactly why this
    is a deliberate, separately-invoked action rather than part of the daily job.
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT ROUND((data_length + index_length) / 1048576, 1) AS size_mb
               FROM information_schema.tables
               WHERE table_schema = DATABASE() AND table_name = 'tta_trip_gps'""")
        size_mb = float(cur.fetchone()["size_mb"] or 0)
        cur.execute("SELECT @@datadir AS d")
        datadir = cur.fetchone()["d"]

    # Only probe the local filesystem when MySQL actually runs here. For a
    # remote server `datadir` names a path on THAT host, and checking it locally
    # would report an unrelated volume's free space — a confidently wrong number
    # is worse than no number, so we report None and let force decide.
    local = str(settings.DB_HOST).lower() in ("localhost", "127.0.0.1", "::1", "")
    free_mb = _free_mb(datadir) if local else None

    plan = {"status": "ok", "table": "tta_trip_gps", "size_mb": round(size_mb, 1),
            "datadir": datadir, "free_mb": round(free_mb, 1) if free_mb is not None else None,
            "needs_mb": round(size_mb * RECLAIM_HEADROOM, 1),
            "headroom_x": RECLAIM_HEADROOM, "db_host": settings.DB_HOST,
            "preflight": "checked" if free_mb is not None else
                         ("skipped: remote db host" if not local else "skipped: datadir unreadable"),
            "dry_run": dry_run}

    needed_mb = size_mb * RECLAIM_HEADROOM
    # FAIL CLOSED when free space is unknown. The comment below used to say
    # "let force decide", but the refusal was gated on `free_mb is not None`,
    # so an unreadable datadir (remote DB_HOST, ACL-protected path) skipped the
    # check entirely and `force` was never consulted — the dry run even
    # returned "ok", green-lighting an OPTIMIZE TABLE straight into ENOSPC.
    if free_mb is None and not force:
        return {**plan, "status": "refused",
                "reason": (f"cannot read free space ({plan['preflight']}), and this "
                           f"rebuild needs ~{needed_mb:.0f} MB. Pass force=True to "
                           f"proceed without a disk check.")}
    if free_mb is not None and free_mb < needed_mb and not force:
        return {**plan, "status": "refused",
                "reason": (f"needs ~{needed_mb:.0f} MB free to rebuild safely "
                           f"({size_mb:.0f} MB table x {RECLAIM_HEADROOM} headroom for "
                           f"undo/redo/binlog) but only {free_mb:.0f} MB available on "
                           f"{datadir}. Free space, move the datadir, or pass "
                           f"force=True to override.")}
    if free_mb is None:
        logger.warning("Reclaim pre-flight could not read free space (%s) - "
                       "proceeding WITHOUT a disk check", plan["preflight"])
    if dry_run:
        return plan

    logger.info("OPTIMIZE TABLE tta_trip_gps (%.0f MB, %.0f MB free)", size_mb,
                free_mb if free_mb is not None else -1)
    with conn.cursor() as cur:
        cur.execute("OPTIMIZE TABLE tta_trip_gps")
        cur.fetchall()      # InnoDB replies "recreate + analyze"; drain it
    conn.commit()

    with conn.cursor() as cur:
        cur.execute(
            """SELECT ROUND((data_length + index_length) / 1048576, 1) AS size_mb
               FROM information_schema.tables
               WHERE table_schema = DATABASE() AND table_name = 'tta_trip_gps'""")
        after_mb = float(cur.fetchone()["size_mb"] or 0)

    return {**plan, "size_mb_before": round(size_mb, 1), "size_mb_after": round(after_mb, 1),
            "reclaimed_mb": round(size_mb - after_mb, 1)}


# ============================================
# 2c. BINLOG PURGE (tie log retention to backup coverage)
# ============================================

def _binlog_total_gb(conn) -> tuple[int, float]:
    """(file count, total GB), or (0, 0.0) when binlogs cannot be listed.

    `SHOW BINARY LOGS` raises with log_bin=OFF (ER_NO_BINARY_LOGGING) or without
    REPLICATION CLIENT (ER_SPECIFIC_ACCESS_DENIED) — both ordinary
    single-server setups. Unguarded, that exception escaped the nightly `daily`
    job and failed it every night even though the backup and the GPS purge had
    both succeeded, which teaches operators to ignore the one night it matters.
    """
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW BINARY LOGS")
            rows = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        logger.info("Binary logs not listable (%s) — nothing to purge", e)
        return 0, 0.0
    return len(rows), sum(r["File_size"] for r in rows) / 1073741824


def _has_replicas(conn) -> bool | None:
    """True/False, or None if the server won't tell us (then we refuse)."""
    for stmt in ("SHOW REPLICAS", "SHOW SLAVE HOSTS"):
        try:
            with conn.cursor() as cur:
                cur.execute(stmt)
                return bool(cur.fetchall())
        except Exception:
            continue
    return None


def run_binlog_purge(conn, min_keep_days: int = 2, dry_run: bool = False) -> dict:
    """Drop binary logs that predate the OLDEST retained backup.

    Point-in-time recovery means: restore a dump, then replay binlogs forward
    from it. Logs older than the oldest dump we still keep can never be replayed,
    so they are dead weight — but they are dead weight ON THE DATA VOLUME. On
    2026-08-26 the 12.5M-row GPS purge wrote ~4 GB of binlog and took C: from
    6.7 GB free down to 2.3 GB: the cleanup nearly caused the disk-full error it
    was cleaning up after.

    Tying the cutoff to backup coverage keeps every retained dump replayable,
    instead of guessing with a fixed window. Refuses when replication is
    configured (a replica may still need those logs) or when no backup exists.
    """
    files, gb_before = _binlog_total_gb(conn)
    if not files:
        return {"status": "skipped", "binlog_files": 0, "binlog_gb": 0.0,
                "reason": "no binary logs to purge (log_bin off, or not listable)"}

    replicas = _has_replicas(conn)
    if replicas is not False:
        return {"status": "refused", "binlog_files": files, "binlog_gb": round(gb_before, 2),
                "reason": ("replication is configured or could not be determined; "
                           "purging binlogs could break a replica")}

    backups = sorted(_backup_dir().glob("smart_truck_*.sql.gz"), key=lambda p: p.stat().st_mtime)
    if not backups:
        return {"status": "refused", "binlog_files": files, "binlog_gb": round(gb_before, 2),
                "reason": ("no backup found in %s — purging binlogs without a dump to "
                           "replay onto would leave no recovery path" % _backup_dir())}

    oldest_backup = datetime.fromtimestamp(backups[0].stat().st_mtime)
    # Never purge very recent logs even if a backup is newer — cheap insurance
    # against a dump that turns out to be unreadable.
    floor = datetime.now() - timedelta(days=min_keep_days)
    cutoff = min(oldest_backup, floor)

    plan = {"status": "ok", "binlog_files": files, "binlog_gb_before": round(gb_before, 2),
            "oldest_backup": backups[0].name, "oldest_backup_at": oldest_backup.isoformat(),
            "cutoff": cutoff.isoformat(), "min_keep_days": min_keep_days, "dry_run": dry_run}
    if dry_run:
        return plan

    with conn.cursor() as cur:
        cur.execute("PURGE BINARY LOGS BEFORE %s", (cutoff.strftime("%Y-%m-%d %H:%M:%S"),))
    files_after, gb_after = _binlog_total_gb(conn)
    logger.info("Purged binlogs before %s: %d -> %d files, %.2f -> %.2f GB",
                cutoff, files, files_after, gb_before, gb_after)
    return {**plan, "binlog_files_after": files_after,
            "binlog_gb_after": round(gb_after, 2),
            "freed_gb": round(gb_before - gb_after, 2)}


# ============================================
# 3. STATUS
# ============================================

def maintenance_status(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT table_name AS tbl, table_rows AS approx_rows,
                      ROUND((data_length + index_length) / 1048576, 1) AS size_mb
               FROM information_schema.tables
               WHERE table_schema = %s
               ORDER BY (data_length + index_length) DESC""",
            (settings.DB_NAME,),
        )
        tables = cur.fetchall()
        cur.execute("SELECT MIN(dt_message) AS oldest, MAX(dt_message) AS newest, COUNT(*) AS pings FROM tta_trip_gps")
        gps = cur.fetchone()
        cur.execute(
            """SELECT COUNT(*) AS purgeable FROM tta_trips t
               WHERE COALESCE(t.dt_trip_end, t.dt_trip_ata, t.dt_trip_start)
                     < NOW() - INTERVAL %s DAY
                 AND EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)
                 AND {}""".format(FENCE_GUARD_SQL.format(alias="t")),
            (settings.GPS_RETENTION_DAYS,),
        )
        purgeable = cur.fetchone()["purgeable"]
        # The number to watch. It should be ~0. Anything else means geofence
        # derivation has stalled and pings are accumulating that the purge is
        # deliberately refusing to touch.
        cur.execute(
            """SELECT COUNT(*) AS blocked FROM tta_trips t
               WHERE COALESCE(t.dt_trip_end, t.dt_trip_ata, t.dt_trip_start)
                     < NOW() - INTERVAL %s DAY
                 AND EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)
                 AND NOT {}""".format(FENCE_GUARD_SQL.format(alias="t")),
            (settings.GPS_RETENTION_DAYS,),
        )
        blocked = cur.fetchone()["blocked"]

    backups = sorted(_backup_dir().glob("smart_truck_*.sql.gz"),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    return {
        "db_size_mb": round(sum(t["size_mb"] or 0 for t in tables), 1),
        "tables": tables,
        "gps": {**gps, "oldest": str(gps["oldest"]), "newest": str(gps["newest"])},
        "retention_days": settings.GPS_RETENTION_DAYS,
        "retention_mode": settings.GPS_RETENTION_MODE,
        "trips_awaiting_purge": purgeable,
        "trips_blocked_from_purge": blocked,
        "fence_guard": ("pings are retained until geofence derivation, stop extraction and "
                        "the route trace have all processed the trip; a non-zero "
                        "trips_blocked_from_purge means one of them is behind (run "
                        "scripts/catchup_trip_derivations.py), not that the purge is broken"),
        "backups": [{"file": b.name, "size_mb": round(b.stat().st_size / 1e6, 2),
                     "created": datetime.fromtimestamp(b.stat().st_mtime).isoformat()}
                    for b in backups[:10]],
        "backup_keep": settings.BACKUP_KEEP,
        "schedule_hint": "schtasks /Create /SC DAILY /ST 02:00 /TN SmartTruckMaintenance "
                         "/TR \"python -m backend.app.services.db_maintenance daily\"",
    }


# ============================================
# CLI (for Task Scheduler)
# ============================================

if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent.parent))
    from config.database import db_session

    argv = sys.argv[1:]
    action = argv[0] if argv else "status"
    flags = set(argv[1:])
    dry = "--dry-run" in flags
    force = "--force" in flags
    # Deliberate override: purge pings for trips geofence derivation has never
    # seen. That data is unrecoverable afterwards — see FENCE_GUARD above.
    no_guard = "--ignore-fence-guard" in flags
    days = next((int(a.split("=", 1)[1]) for a in flags if a.startswith("--days=")), None)
    mode = next((a.split("=", 1)[1] for a in flags if a.startswith("--mode=")), None)

    def _out(v):
        print(json.dumps(v, indent=2, default=str))

    if action == "daily":
        # Backup, then GPS purge, then binlog purge. RECLAIM IS NOT HERE ON
        # PURPOSE — see module docstring. Order matters: the backup runs first so
        # it counts as recovery coverage, and the binlog purge runs last so it
        # reclaims the log the GPS purge just generated.
        _out(run_backup())
        with db_session() as conn:
            _out(run_gps_purge(conn, retention_days=days, dry_run=dry, mode=mode,
                               ignore_fence_guard=no_guard))
            _out(run_binlog_purge(conn, dry_run=dry))
    elif action == "backup":
        _out(run_backup())
    elif action == "purge":
        with db_session() as conn:
            _out(run_gps_purge(conn, retention_days=days, dry_run=dry, mode=mode,
                               ignore_fence_guard=no_guard))
    elif action == "binlogs":
        with db_session() as conn:
            _out(run_binlog_purge(conn, dry_run=dry))
    elif action == "reclaim":
        with db_session() as conn:
            _out(run_gps_reclaim(conn, force=force, dry_run=dry))
    else:
        with db_session() as conn:
            _out(maintenance_status(conn))
