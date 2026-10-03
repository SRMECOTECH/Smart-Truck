# ETL consignor list in the database

**Date:** 2026-08-26
**Status:** Approved for planning. Survived a 5-agent refute panel (see
"What the council changed" below — 4 of 5 original claims were refuted and the
design was reworked).

## What we want

Today the list of consignors the ETL pulls comes from `.env TMS_ENTITY_IDS`
(currently `540`), with an optional DB override buried in an `app_settings`
JSON blob. We want it in the database as real rows, so adding a consignor there
makes the next scheduled run pick it up. Every scheduled run pulls every
configured consignor. No consignor id anywhere in the code.

## Decisions already made

| Decision | Choice |
|---|---|
| Where the list lives | Flag column on the existing `consignors` table |
| Watermark | Per consignor, not one global |
| Catching up a consignor that is behind | Bounded chunk loop inside `run_sync` |
| Scope | Consignor config only. The GPS volume problem is separate work. |
| Unresolvable-GPS-window trips | Fix in this work — mark deferred, retry them |

## Why this also matters right now

The scheduled sync is switched off. `run_sync` computes
`window_start = (watermark or window_end) - lookback`
(`backend/app/services/tta_api_sync.py:372`). `lookback_minutes` is an overlap
subtracted from the watermark, not a cap, and `set_watermark` (`:398`) is never
called on the failure path. So a failed run leaves the watermark stale and the
next window is bigger — it spirals. With the watermark stuck at 2026-08-01 one
run fetched 22,723,069 pings and exhausted the box.

Section 5 below (day chunks, watermark advanced per chunk) is the fix that was
asked for before the sync can be turned back on. A clamp is not needed —
chunking bounds each fetch to one day and, unlike a clamp, does not skip the
history in between.

---

## 1. Schema

New file `migrations/add_etl_consignor_config.sql`, registered in
`bootstrap.py:99-117` **after** the `schema_tta.sql` entry. Registered before
it, on a fresh database the ALTER hits MySQL 1146, which pymysql raises as
`ProgrammingError`. `_apply_sql_file` catches only `OperationalError`
(`bootstrap.py:77`), so the whole migration list after that point is skipped and
`main.py:27-29` swallows the exception. The app boots with a half-applied schema
and 500s later at query time.

```sql
ALTER TABLE consignors ADD COLUMN b_etl_enabled TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE consignors ADD COLUMN dt_etl_watermark DATETIME NULL;
ALTER TABLE consignors ADD INDEX idx_consignors_etl (b_etl_enabled);

CREATE TABLE IF NOT EXISTS etl_gps_deferred (
    i_trip_no     BIGINT PRIMARY KEY,
    i_cnr_id      INT NULL,
    s_reason      VARCHAR(32) NOT NULL,      -- 'no_window' | 'fetch_failed'
    i_attempts    INT NOT NULL DEFAULT 0,
    dt_first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    dt_last_try   DATETIME NULL,
    dt_resolved   DATETIME NULL,
    INDEX idx_etl_gps_deferred_open (dt_resolved, i_cnr_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

Three separate `ALTER` statements, not one combined statement.
`_split_statements` splits on `;` and `_apply_sql_file` swallows 1060 and 1061
per statement, so a partly-applied file finishes itself on the next boot. A
combined `ALTER` dies whole at the first duplicate clause and the later clauses
never apply — that is the bug in `add_consignor_dimension.sql:16-19`.

`dt_etl_watermark` is plain `DATETIME NULL` with **no `ON UPDATE
CURRENT_TIMESTAMP`**. `dt_modified` (`schema_tta.sql:21`) has that clause and
gets updated by the ingest upsert even though it is never in the row dict. Copy
that pattern here and every consignor rename silently resets the watermark.

Add both columns to the `CREATE TABLE consignors` in `schema_tta.sql` as well.
That matches what `add_gps_ping_count.sql` and `add_trip_closed_at.sql` do, and
it fixes `scripts/reset_database.py:55-66`, which drops the database and
rebuilds from only `schema.sql` and `schema_tta.sql` — it applies none of the
`add_*.sql` files, so without this a reset loses the columns until the next boot.

### Why ingest cannot clobber the new columns

`_upsert` (`tta_ingestion.py:577-585`) builds both the column list and the
`ON DUPLICATE KEY UPDATE` clause from `row.keys()`, and the consignors call
(`:620-623`) passes only `i_cnr_id` and `s_cnr_name`. It is the only write to
`consignors` in the repo — there is no `REPLACE INTO` and no `TRUNCATE`
anywhere, and `data_migration.py`'s `DELETE`+`INSERT` templating only covers the
four summary tables (`:680-734`).

Do not rely on that as the whole argument, though. The row dict bounds what is
*assigned*, not what is *modified* — see the `dt_modified` case above. The
column declarations are what actually keep these two safe.

## 2. Where the consignor list comes from

New module `backend/app/services/etl_consignors.py`.

| Function | SQL |
|---|---|
| `get_enabled(conn)` | `SELECT i_cnr_id, dt_etl_watermark FROM consignors WHERE b_etl_enabled=1 ORDER BY i_cnr_id` |
| `list_all(conn)` | all rows plus enabled flag, watermark, trip count — for the screen |
| `enable(conn, cnr_id)` | `INSERT INTO consignors (i_cnr_id, s_cnr_name, b_etl_enabled) VALUES (%s, CONCAT('CNR-', %s), 1) ON DUPLICATE KEY UPDATE b_etl_enabled=1` |
| `disable(conn, cnr_id)` | `UPDATE consignors SET b_etl_enabled=0 WHERE i_cnr_id=%s` |
| `get_watermark(conn, cnr_id)` / `set_watermark(conn, cnr_id, ts)` | read/write `dt_etl_watermark` |

`enable` must be `INSERT ... ON DUPLICATE KEY UPDATE`, never a bare `UPDATE`.
`consignors` rows are created only by ingest (`tta_ingestion.py:619-624`), so a
consignor that has never been pulled has no row. An `UPDATE`-only path is a
no-op for exactly the case this feature exists to serve: the consignor is never
enabled, so it is never fetched, so it never gets a row.

Side effect the operator should know about: enabling a consignor makes it
immediately visible in the UI switcher with zero trips, and a valid
`?consignor_id` target for `resolve_consignor` (`backend/app/core/consignor.py:66-82`).
That is accepted.

The placeholder name is `CNR-{id}`, the same fallback ingest already uses
(`tta_ingestion.py:622`). The feed overwrites it with the real name on the first
successful sync. That is wanted, not a bug — it is also why the operator is not
asked to type a name.

## 3. An empty consignor list must be a hard error

This is the most important fix in the spec.

With `entity_ids == []` today, `fetch_blocks` (`tta_api_sync.py:181`) iterates
zero entities and returns `([], [])` without raising. From there:

* `run_sync` — `blocks` empty, `gps_failures` empty, so `:398
  set_watermark(conn, window_end)` **fires**. The watermark advances across a
  window nothing was fetched for, and the run records `status: "ok"`.
* `run_backfill` — `:611 if blocks:` is false, no error is appended, `percent`
  climbs to 100, and `:635` returns `status: "ok"` with 0 trips. A green
  backfill that fetched nothing.

Guard it at the source rather than at each call site:

```python
def fetch_blocks(since, until, entity_ids):
    if not entity_ids:
        raise ValueError("fetch_blocks called with no entity ids")
```

`run_sync` with no enabled consignors records a run with
`status="no_consignors"`, logs it, and **touches no watermark**. `run_backfill`
does the same. Neither ever reports `"ok"`.

This has to land in the same commit as the `TMS_SYNC_READY` change in section 7.
Right now `TMS_SYNC_READY` requiring a non-empty `TMS_ENTITY_ID_LIST` is the
only thing stopping the watermark-advance path above — `main.py:33` just never
starts the scheduler. Remove that check first and a config gap becomes silent
data loss.

## 4. Window helpers

Two pure functions, no DB, testable like `backend/app/tests/test_date_window.py`.

```python
def start_cursor(watermark, now, *, lookback_min, initial_lookback_days):
    """Where this consignor resumes. NULL watermark means never synced."""
    if watermark is None:
        return now - timedelta(days=initial_lookback_days)
    return watermark - timedelta(minutes=lookback_min)


def next_window(cursor, now, *, max_chunk_days):
    """Next [since, until) chunk, or None when caught up."""
    if cursor >= now:
        return None
    return cursor, min(cursor + timedelta(days=max_chunk_days), now)
```

The lookback overlap is applied once per run at the resume point, not per chunk.
Applied per chunk, successive chunks would overlap each other and re-fetch the
same GPS repeatedly. Chunks after the first are contiguous (`cursor = until`).

Chunks are measured in **days**. `TMS_TRIP_DATE_FORMAT` is `%Y/%m/%d`
(`config/settings.py:139`), so both ends of the window floor to a date — a
one-hour chunk sends `fromDate == toDate` and pulls the whole day anyway. Sub-day
chunking gives identical memory use and roughly 24x the GPS calls.

## 5. The `run_sync` loop

```python
targets = deque(
    {"id": c["i_cnr_id"], "cursor": start_cursor(c["dt_etl_watermark"], now, ...)}
    for c in get_enabled(conn)
)
budget = cfg["max_chunks_per_run"]

while targets and budget > 0:
    t = targets.popleft()
    w = next_window(t["cursor"], now, max_chunk_days=cfg["max_chunk_days"])
    if w is None:
        continue                                   # caught up, drop it
    since, until = w
    try:
        blocks, failures = fetch_blocks(since, until, [t["id"]])
        budget -= 1
        if blocks:
            ingest_blocks(conn, blocks, refresh_waypoint_registry=False)
        if any(f["reason"] == "fetch_failed" for f in failures):
            continue                               # hold this consignor only
        set_watermark(conn, t["id"], until)
        t["cursor"] = until
        targets.append(t)                          # back of the queue
    except Exception as e:
        budget -= 1
        record_consignor_error(t["id"], e)
        continue                                   # do not block the others
```

`popleft` / `append` on a deque, not `for t in list(targets)`. A head-restarting
loop starves: if the number of lagging consignors is greater than
`max_chunks_per_run`, everything past index `budget` is skipped on every pass of
every run and its watermark never moves. Caught-up targets are dropped before
`budget` is spent, so they never relieve the pressure.

The `try/except` around each chunk is required. `ingest_blocks` re-raises
(`tta_ingestion.py:704-708`) and `_request` raises on any non-2xx
(`tta_api_sync.py:88`). Without it, one deterministic failure — the observed
`(1114, "The table 'tta_trip_gps' is full")`, for instance — aborts the whole
loop, and every consignor behind it in the queue is skipped on every run.

### The invariant

> Consignor C's watermark advances to `until` only when the chunk
> `[since, until)` was fully captured for C: trips ingested, and every trip's GPS
> either fetched or recorded as deferred. A GPS *fetch failure* stops C for this
> run at its last good watermark. Other consignors are unaffected.

Ordering is what makes a crash safe: `ingest_blocks` commits per block
(`tta_ingestion.py:673`) and the watermark write is a later, separate commit. A
crash anywhere leaves the watermark at or behind real coverage, so the next run
re-fetches and the DB dedup absorbs it (`INSERT IGNORE` on `uq_gps_ping`,
upsert on `i_trip_no`). Watermarks already committed for other consignors were
each earned by a fully-ingested chunk, so leaving them committed is correct.

Budget exhaustion is safe because the `budget > 0` check is at the top of the
iteration — no chunk is ever cut between `ingest_blocks` and `set_watermark`.

### What each run records

`record_consignor_error(cnr_id, exc)` appends to an in-run list and writes an
`log_event("run", ...)` line with the consignor id, chunk window and error
string. It never raises — a failure to record must not abort the loop.

`tta_sync_runs` (DDL at `tta_api_sync.py:250-269`) currently has one
`window_start` / `window_end` pair per run, which no longer describes a run that
covers several consignors over several chunks. Change:

* `window_start` = earliest chunk `since` across the run, `window_end` = latest
  chunk `until`. Both nullable, both null on a `no_consignors` run.
* New columns `consignors_synced INT` and `chunks_processed INT`, added the same
  way `gps_failed` was (`_bootstrap_runs` at `:272-281`: `CREATE TABLE IF NOT
  EXISTS` plus a swallowed `ALTER TABLE ADD COLUMN`).
* `status` gains `no_consignors` alongside the existing `ok` / `partial` /
  `error`.

Per-consignor detail is not added to `tta_sync_runs`. It goes to the ETL event
log via `log_event`, which already takes arbitrary keyword arguments and is
already surfaced by `GET /tta/sync/logs` (`tta_sync.py:70`).

## 6. Deferred GPS

`_build_block_safe` (`tta_api_sync.py:144-169`) currently returns
`(block, trip_no_or_None)`. Two different situations collapse into that `None`:

* GPS fetched fine.
* `not (vehicle and frm and to)` (`:159-161`) — no resolvable GPS window, so
  nothing was fetched, and it is returned as *not a failure*. The watermark
  advances past it and the pings are never retrieved.

The second case is live: 32 rows in `tta_trips` have both `dt_trip_ata` and
`dt_trip_end` null, and one recent run returned 8170 trips but attempted only
8130 GPS fetches. The module docstring's "GPS is never silently dropped"
(`:151-152`) and the comment at `config/settings.py:144-145` are both wrong for
this branch.

It matters more after this change, not less. Today's 25-day-stale watermark
means every run re-queries the whole range, so those trips get retried by
accident. A working per-consignor watermark collapses the overlap to
`lookback_minutes` and the loss becomes permanent.

Change `_build_block_safe` to return `(block, failure_or_None)` where `failure`
is a dict `{"trip_no": ..., "reason": "no_window" | "fetch_failed"}`. Arity is
unchanged, so `run_backfill`'s `len(gps_failures)` and truthiness checks keep
working.

* `fetch_failed` — hold the watermark, as today.
* `no_window` — do **not** hold the watermark (re-fetching the same window will
  not help), and write a row to `etl_gps_deferred`.

Add `retry_deferred_gps(conn, limit)`, run once per sync, bounded by `limit`. It
re-reads those trips from `tta_trips`; once upstream fills in `dt_trip_ata` or
`dt_trip_end` the window resolves, the GPS is fetched and ingested, and
`dt_resolved` is set. `i_attempts` and `dt_last_try` make a permanently stuck
trip visible instead of invisible.

## 7. Readiness and the empty-list case

`TMS_SYNC_READY` (`config/settings.py:174-180`) drops `TMS_ENTITY_ID_LIST` and
becomes credentials only: `TMS_AUTH_URL`, `TMS_API_BASE_URL`, `TMS_USERNAME`,
`TMS_AUTH_KEY`. It has six readers — `main.py:33`, `tta_sync.py:40,95,123,150`,
`tta_api_sync.py:539` — all of which then mean "credentials are configured".

"Are any consignors enabled" becomes a separate value on
`GET /tta/sync/status` and `GET /tta/sync/settings`. The ETL screen banner
(`frontend/src/pages/EtlSync.tsx:139-144`) must distinguish the two, because
with credentials present and zero consignors enabled the current banner would
show `Ready: yes`, `Entities: —`, an enabled "Run sync now" button, and no
warning at all.

## 8. One-time seed

`seed_etl_consignors(conn)` in `etl_consignors.py`, called from
`bootstrap_database()` after the migration, all in one transaction:

1. Guard: `SELECT s_value FROM app_settings WHERE s_key='etl_consignor_seed_done'`
   with **raw SQL**. Do not use `get_setting` — `tta_config.py:45` filters stored
   keys against the `default` dict it was passed, so a guard key read through it
   can come back absent on every boot and the guard never trips.
2. Source the ids: the stored `app_settings.tta_sync_config` `entity_ids` first,
   `.env TMS_ENTITY_IDS` second. That order matters — `effective_entity_ids`
   (`tta_sync_config.py:86`) returns `ids if ids else settings.TMS_ENTITY_ID_LIST`,
   so the DB value is what is actually in effect today, and `EtlSync.tsx:111`
   writes it on every "Save & apply". Seeding from `.env` alone migrates the
   source that loses.
3. `enable()` each id.
4. Seed each `dt_etl_watermark` from the existing global watermark
   (`app_settings.tta_api_sync` → `last_synced`).
5. Write the guard flag and commit once.

A guard is genuinely needed. `bootstrap_database()` runs on every startup and is
idempotent only because `_apply_sql_file` swallows a fixed set of DDL error
codes (`bootstrap.py:35-42`). A DML `UPDATE` never errors, it just re-applies.
There is no applied-migrations ledger in this repo. Unguarded, an operator who
disables consignor 540 would have it re-enabled on the next restart. The seed
also cannot live in the `.sql` file, both because it must read `.env` and
because statements there are executed independently with no one-shot semantics.

Step 4 means the first boot inherits the 25-day-stale watermark. That is
correct — the data really is 25 days behind. At `max_chunk_days=1` and
`max_chunks_per_run=24` it converges in about two runs.

## 9. Config keys

Add to `tta_sync_config._defaults()` (`tta_sync_config.py:23-30`):

| Key | Default |
|---|---|
| `max_chunk_days` | 1 |
| `max_chunks_per_run` | 24 |
| `initial_lookback_days` | 30 |

They must go in `_defaults()`. `get_setting` drops stored keys that are not in
the default dict (`tta_config.py:45`), and `save_sync_config` rebuilds its
output from that filtered read and writes it back whole
(`tta_sync_config.py:41-43,78`) — so a key missing from `_defaults()` is erased
from the database the first time someone clicks "Save & apply".

`entity_ids` comes out of `_defaults()` and out of `SyncSettingsBody`
(`tta_sync.py:87`) — but only after the seed has read it.

## 10. API and screen

* `GET /api/v1/tta/sync/consignors` — id, name, enabled, watermark, trip count.
* `PUT /api/v1/tta/sync/consignors/{cnr_id}` — body `{"enabled": bool}`.

On the ETL screen, the free-text "Entity IDs" input (`EtlSync.tsx:287-293`) is
**removed**, not just unbound. It currently reads `form.entity_ids.join(', ')`
with no optional chaining and the field is typed as a required `number[]`
(`etlSync.ts:7`), so dropping it from the API response without removing the
input throws and takes down the page render. Its hint text
("blank = use .env TMS_ENTITY_IDS") is wrong after this change either way.

It is replaced by the consignor list with per-row enable/disable toggles and
each consignor's watermark. `EtlSync.tsx:168`'s "Entities" stat already uses
`(status?.entity_ids || [])` and is safe, but should show consignor names.

The `entity_ids` field in `GET /tta/sync/config` (`tta_sync.py:159`) reads
`settings.TMS_ENTITY_ID_LIST` directly. It has no in-repo caller — it is a docs
and ops surface — but it must be repointed at the table or removed, otherwise it
reports a value that no longer drives anything, or raises `AttributeError` if the
setting is deleted.

### The watermark display

`get_sync_status` returns a single `watermark` read from the old global
`app_settings` key (`tta_api_sync.py:522-546`), and `EtlSync.tsx:166` renders it
as "Watermark (last synced)". Once watermarks are per consignor that key stops
being written, so the field would sit at "—" forever while the sync is working
normally.

Replace it with `watermarks`, a list of `{cnr_id, name, watermark, behind_days}`
from `get_enabled(conn)`. The screen shows the oldest watermark as the headline
number and the per-consignor breakdown in the consignor list from section 10. A
consignor that is stuck — held by a `fetch_failed`, or starved — shows up as a
watermark that is not moving, which is the only way that condition is visible.

Keep the `watermark` scalar in the response for one release, populated with the
oldest per-consignor value, so the MCP `sync_status` tool
(`MCP/smart-truck-servers/backend_server.py:482-484`) does not break silently.

The old `app_settings` row `tta_api_sync` is read once by the seed (section 8)
and never written again. Leave it in place — it is a useful record of what the
watermark was at cutover. Do not delete it in this change.

## 11. `run_backfill`

* Source its entity list from `get_enabled(conn)` instead of
  `effective_entity_ids(get_sync_config(conn))` (`tta_api_sync.py:599`).
* Empty list is a hard error, never `"ok"` (section 3).
* Accept an optional `entity_ids` argument so a backfill can be scoped to one
  consignor.
* Keep calling `fetch_blocks` once per date chunk with the **full** list. Do not
  add a per-consignor loop inside it — `total_chunks` (`:583-587`) and
  `percent` (`:631`) are computed from dates alone and would both be wrong.
* It still does not touch watermarks. Backfill fills history; the scheduled sync
  owns the tail.

## 12. Tests

Pure, no DB:

* `start_cursor` — NULL watermark gives `now - initial_lookback_days`; a real
  watermark gives `watermark - lookback_min`.
* `next_window` — returns None when caught up, caps at `max_chunk_days`, clamps
  the last chunk to `now`, and produces contiguous chunks.
* Deque fairness — with more lagging targets than `max_chunks_per_run`, every
  target advances across successive simulated runs. This is the starvation
  regression guard.

With the `db_available` fixture:

* `enable()` on a `cnr_id` with no row creates it with the `CNR-{id}`
  placeholder.
* A consignors ingest upsert leaves `b_etl_enabled` and `dt_etl_watermark`
  unchanged.
* Running the seed twice does not re-enable a consignor that was disabled in
  between.

Regression guards for the two silent-success paths, which are the ones that
actually bite:

* `fetch_blocks(since, until, [])` raises.
* `run_sync` with no enabled consignors leaves every `dt_etl_watermark`
  untouched and does not report `"ok"`.

There are currently no tests referencing `entity_ids`, `TMS_SYNC_READY` or the
watermark at all, so none of this has a net today.

## What this does not fix

* **GPS volume.** Chunking the trip-report window does not bound ping volume.
  GPS is windowed per trip from `booking_date` to `ata_out`
  (`tta_api_sync.py:156-163`), independent of the chunk — measured spans are
  p50 37.8h, p99 259h, max 645h, and 150 trips book before the report window
  even starts. The 22.7M-ping run that filled `tta_trip_gps` would not have been
  prevented by this design. Separate work, deliberately out of scope.
* **Thread pool concurrency with many consignors.** `run_sync` now calls
  `fetch_blocks` once per consignor per chunk, and `fetch_blocks` takes a serial
  no-pool path when `len(trips) <= 1` (`tta_api_sync.py:193-200`). With more
  than about three consignors averaging fewer than eight trips per chunk, GPS
  pulls serialise where they previously shared one 8-wide pool. No impact at the
  current single-consignor deployment. Documented, not solved.
* **Trips with no `trip_no`** are still dropped with no flag and no log
  (`tta_api_sync.py:187-189`, `tta_ingestion.py:614-616`).
* **`ingest_blocks` returns `status: "ok"` with a non-empty `errors` list**
  (`tta_ingestion.py:641-643`); the watermark decision never consults it.
* **`run_tta_schema` does not strip `USE smart_truck;`** the way `bootstrap.py:57`
  does (`tta_ingestion.py:565-567`), so `POST /api/v1/tta/schema` ignores
  `DB_NAME`. Unrelated, found during review, worth a separate ticket.

## What the council changed

Five refute agents, one claim each. One survived.

**Survived.** Migration idempotency — verified by execution against MySQL 8.0.45
and pymysql 1.1.1 (pinned at `backend/requirements.txt:3`): errors 1060 and 1061
are raised as `OperationalError` and are caught. Added the two preconditions the
original claim did not state: file position after `schema_tta.sql`, and file
location in `migrations/`.

**Refuted, and what changed as a result.**

1. *"The row dict bounds what `_upsert` modifies, so the new columns are safe."*
   `dt_modified` already disproves it. Result: `dt_etl_watermark` is declared
   with no `ON UPDATE` clause, and the columns were added to `schema_tta.sql`
   because `reset_database.py` does not apply `add_*.sql`.
2. *"The proposal preserves the no-GPS-lost invariant."* It did not — it makes
   the `no_window` branch permanent. Result: section 6. Also produced the
   day-chunking fix (`%Y/%m/%d` makes sub-day chunks a 24x no-op), the deque
   rotation (head-restart starvation), and the per-chunk `try/except`
   (head-of-line blocking).
3. *"Per-consignor `fetch_blocks` calls are equivalent and `run_backfill` is
   untouched."* Both false. Result: section 11, plus the `len(trips) <= 1`
   limitation being documented rather than hidden.
4. *"Nothing else breaks."* Nine consumers did. Result: sections 3, 7, 9 and 10.

One claim the council raised and I am not accepting as written: that sourcing
targets from `consignors` is a bootstrap deadlock. It is, but only for an
`UPDATE`-only management path. `INSERT ... ON DUPLICATE KEY UPDATE` (section 2)
avoids it, and that was already the plan.
