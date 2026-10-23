"""Run control for the ETL: Stop / Force stop, and live progress.

Only one ETL run is active at a time (zonal sync, local sync, backfill,
reconcile or replay all hold the shared _sync_lock), so one control record per
process is enough. The backend runs as a single process (see the Dockerfile).

Python threads cannot be killed, so stopping is cooperative:
  - Stop       -> checkpoint() raises at the next batch boundary: the batch in
                  hand is stored, then the run ends as "stopped".
  - Force stop -> check_force() also raises before every eTrans call, so the
                  batch being fetched is abandoned within one API call
                  (at most TMS_API_TIMEOUT seconds).
Either way the watermark is not advanced, so the next run redoes the window;
every write is an idempotent upsert.

The history-load CLI (initial_load) runs in its own process and is stopped
with Ctrl-C / kill, not from the screen.
"""
import threading
import time
from datetime import datetime


class StopRequested(Exception):
    def __init__(self, force: bool, reason: str | None = None):
        self.force = force
        self.reason = reason or ("force stopped by operator" if force else "stopped by operator")
        super().__init__(self.reason)


_lock = threading.Lock()
_active: dict = {}
_stop: str | None = None          # None | "stop" | "force"
_reason: str | None = None        # why, for the run record (operator / backend shutdown)


def begin(feed: str, kind: str, trigger: str, **extra) -> None:
    """Mark a run as active. Call right after taking the sync lock."""
    global _stop, _reason
    with _lock:
        _stop = _reason = None
        _active.clear()
        _active.update(feed=feed, kind=kind, trigger=trigger,
                       started_at=datetime.now().isoformat(timespec="seconds"),
                       phase="starting", **extra)


def progress(**fields) -> None:
    with _lock:
        if _active:
            _active.update(fields)


def end() -> None:
    global _stop, _reason
    with _lock:
        _active.clear()
        _stop = _reason = None


def active() -> dict:
    with _lock:
        return {**_active, "stop_requested": _stop} if _active else {}


def request_stop(feed: str | None = None, force: bool = False, reason: str | None = None) -> bool:
    """Ask the active run to stop. False when nothing (of that feed) runs."""
    global _stop, _reason
    with _lock:
        if not _active or (feed and _active.get("feed") != feed):
            return False
        _stop = "force" if force else (_stop or "stop")
        _reason = reason or _reason
        _active["phase"] = "stopping (force)" if force else "stopping after this batch"
        return True


def checkpoint() -> None:
    """Batch boundary: honour Stop and Force stop."""
    if _stop:
        raise StopRequested(_stop == "force", _reason)


def check_force() -> None:
    """Before every eTrans call: honour Force stop only."""
    if _stop == "force":
        raise StopRequested(True, _reason)


def stop_for_shutdown(timeout_s: float = 8.0) -> bool:
    """Backend stopping (deploy, restart): force-stop the active load and give
    it a moment to record itself as "stopped". Without this the process died
    under the run, which was recorded as an error ("cannot schedule new futures
    after interpreter shutdown", 2026-10-23) and turned the status page to
    failing. The next run redoes the window either way."""
    if not request_stop(None, force=True, reason="stopped: backend shutting down"):
        return False
    end_at = time.monotonic() + timeout_s
    while _active and time.monotonic() < end_at:
        time.sleep(0.2)
    return True


def sleep(seconds: float) -> None:
    """time.sleep that a Force stop interrupts (retry back-offs)."""
    end_at = time.monotonic() + seconds
    while True:
        check_force()
        left = end_at - time.monotonic()      # read the clock once: never negative
        if left <= 0:
            return
        time.sleep(min(1.0, left))
