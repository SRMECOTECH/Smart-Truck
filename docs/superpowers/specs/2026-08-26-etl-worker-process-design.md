# ETL sync in its own process

**Date:** 2026-08-26
**Status:** REJECTED — did not survive adversarial review (2026-08-26). Kept for
the record; do not implement as written.
**Superseded by:** bound the sync window + advance the watermark per chunk,
reusing the day-chunking `run_backfill` already has.

## Why this was rejected

A five-agent refute panel killed 4 of the 5 load-bearing claims:

1. **"Scheduler co-location caused the API starvation" — REFUTED.** `backend.log`
   contains 104,199 NUL bytes (first at byte 8196): two processes appending with
   independent file offsets. The zombie listener and the live backend were
   interleaving one log, so the 198k–409k ms timings and the healthy ones came
   from different processes. Counter-example: `/health 200 133ms` and
   `kpis 200 4946ms` at 10:20:10, mid-ingest. The scheduler was itself a victim —
   one of its ticks was logged 58 minutes late.
2. **"A dedicated worker is the right fix" — REFUTED.** `fetch_blocks` materialises
   all 22.7 M pings before ingest; memory is the killer and a process split only
   relocates it. The window cap alone addresses it in ~20 lines.
3. **"`GET_LOCK` is a correct cross-process mutex" — REFUTED.** The lock connection
   sits idle across multi-minute HTTP fetches with no ping/reconnect, so session
   death releases it mid-ingest (fails OPEN). MySQL 8 counted locks also make it
   re-entrant, silently defeating skip-if-running.
4. **"The change list is complete" — REFUTED.** `PUT /settings` still calls
   `apply_config()` in the API process, which would spawn a SECOND scheduler
   inside uvicorn — resurrecting the very thing the design removes. Also missed:
   `get_next_run_time()` has 4 call sites not 1; `POST /backfill` keeps the
   heaviest path in-process; `get_sync_status` reads in-process globals that go
   dead; the ETL screen's spinner / "Last run" / backfill progress all render
   null; `_wp_lock` and `POST /waypoints/refresh` were never covered; `stop.ps1`
   would never kill the new worker, making it an orphan of exactly the class
   fixed earlier that day.
5. **"The window is unbounded and a cap is required" — SURVIVES.** This is the
   real defect and the only part worth building.

Caveat on the original write-up: `last_run: 'never'` is an in-memory default
(`tta_api_sync.py:51`), not evidence that no run ever succeeded — one did, ~Aug 1.

---

## Original proposal (rejected — retained for context)


## Problem

`backend/app/core/scheduler.py` starts a `BackgroundScheduler` **inside the
uvicorn worker**. The ETL and the API therefore share one process: one GIL, one
heap, one memory limit, one fate.

Observed on 2026-08-26:

| Symptom | Measurement |
|---|---|
| Dashboard latency while sync ran | 198,000 – 409,000 ms (normally ~600 ms) |
| `/health` (touches nothing) | timed out at 45 s |
| Pings fetched in one run | 22,723,069 |
| Backend process | died on its own during that run |

The overlap guards (`max_instances=1`, `coalesce=True`, a run-level lock) all
worked as designed. They protect the *sync* from itself. Nothing protects the
*API* from the sync.

## Non-goal

This does not change what the sync fetches or how it upserts. It changes only
*where it runs* and *how it is controlled*.

## Architecture

```
   ETL screen                                     etl_worker process
       |                                                  |
       v                                                  |
  PUT /tta/sync/settings                                  |
       |                                                  |
       v                                                  v
  +---------------------+   poll (30 s)   +--------------------------+
  |  tta_sync_config    |<----------------|  APScheduler (in worker) |
  |  enabled, interval  |                 |  reschedules on change   |
  |  lookback, entities |                 +--------------------------+
  |  run_requested_at   |                              |
  +---------------------+                              v
                                            GET_LOCK('tms_sync', 0)
  +---------------------+                              |
  |  tta_sync_state     |<-----------------------------+
  |  next_run, last_run |   worker writes after each (re)schedule / run
  |  watermark          |
  +---------------------+
       ^
       |  GET /tta/sync/status reads (no in-process scheduler to ask)
  API process
```

### Components

**`backend/app/workers/etl_worker.py`** (new) — `python -m backend.app.workers.etl_worker`.
Owns the scheduler. On boot and every 30 s it re-reads `tta_sync_config` and
calls `apply_config` only when the values changed, so editing the interval on
the screen still takes effect live without a restart or any IPC.

**`backend/app/core/scheduler.py`** — unchanged in shape, but now imported by the
worker instead of by `main.py`. `apply_config` gains `next_run_time=now` when
enabling, so re-enabling fires an immediate catch-up run rather than waiting a
full interval (APScheduler's `IntervalTrigger` otherwise defaults `start_date`
to now + interval — verified against apscheduler 3.11.2).

**`backend/app/services/tta_api_sync.py`** — `_sync_lock = threading.Lock()`
(line 49) is in-process and becomes meaningless across processes. Replaced with
MySQL `GET_LOCK('tms_sync', 0)`, which is cluster-wide and auto-releases if the
holder's connection dies, so a crashed worker cannot wedge the lock.

**`backend/app/main.py`** — the lifespan hook no longer starts a scheduler.

**`backend/app/api/tta_sync.py`**
- `POST /run` no longer executes the sync via `BackgroundTasks` (that would put
  it back in the API process). It stamps `run_requested_at` in `tta_sync_config`;
  the worker's 30 s poll picks it up and clears it.
- `GET /status` reads `next_scheduled_run` from `tta_sync_state` instead of
  `get_next_run_time()`, which can no longer see an in-process scheduler.

**`scripts/start.ps1` / `.pids.json`** — a fourth service, `etl`. `stop.ps1`
already kills full process trees as of today's fix, so no change needed there.

## Required companion fix: bound the catch-up window

The 22.7 M-ping run was not a one-off. `run_sync` computes
`window_start = watermark - lookback`, so when a run fails the watermark does not
advance and the *next* window is larger. Observed window: 26 days, despite
`lookback_minutes = 120`. That is a positive feedback loop — each failure makes
the next attempt heavier and more likely to fail.

The worker must cap each run to at most `TMS_SYNC_MAX_WINDOW_DAYS` (default 1)
and advance the watermark per chunk, so a stale watermark catches up over
several cheap runs instead of one unbounded fetch. **Without this, moving the
ETL to its own process only relocates the explosion.**

## Error handling

- Per-tick `try/except` — one bad tick logs and the schedule survives.
- `GET_LOCK(..., 0)` returns immediately; a second runner logs "already running"
  and exits rather than blocking.
- Worker death is visible: `GET /status` shows a stale `next_run`, and the ETL
  screen can surface "worker not reporting".

## Rollback

`ETL_IN_API` (default `false`). Setting it `true` restores the old in-process
scheduler in `main.py`. Lets the change ship without a flag day.

## Testing

1. `GET_LOCK` — two connections, second gets `0`; kill the first, second acquires.
2. Config poll — flip `enabled`/`interval` in the DB, assert reschedule within 30 s.
3. Enable fires immediately — assert `next_run_time <= now + 1s` on enable.
4. Window cap — stale watermark 26 days back yields chunked runs, none exceeding
   the cap.
5. Isolation — with a sync running, assert `/health` stays under 500 ms. This is
   the regression test for the whole exercise.
