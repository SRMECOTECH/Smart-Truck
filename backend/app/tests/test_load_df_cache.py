"""load_df stale-while-refresh: a stale frame is served at once while one background
rebuild runs; an invalidation is never overwritten by a rebuild that started before it."""
import threading
import time

import pandas as pd

from backend.app.services import tta_dashboard as td


def test_stale_frame_served_while_one_background_rebuild_runs(monkeypatch):
    started, release, calls = threading.Event(), threading.Event(), []

    def slow_build(conn, store=True):
        calls.append(store)
        started.set()
        release.wait(5)
        return pd.DataFrame({"v": [2]})

    monkeypatch.setattr(td, "_load_df_locked", slow_build)
    monkeypatch.setattr("backend.app.core.database.get_connection", lambda: type("C", (), {"close": lambda self: None})())
    old = pd.DataFrame({"v": [1]})
    td._CACHE.update(df=old, ts=time.time() - td._CACHE_TTL_S - 1, gen=0)

    assert td.load_df(None) is old          # stale, returned immediately
    assert started.wait(5)
    assert td.load_df(None) is old          # second caller does not start another rebuild
    release.set()
    for _ in range(50):
        if td._CACHE["df"] is not old:
            break
        time.sleep(0.05)
    assert td._CACHE["df"]["v"].tolist() == [2] and calls == [False]
    assert not td._LOAD_LOCK.locked()


def test_invalidation_wins_over_an_older_background_rebuild(monkeypatch):
    release = threading.Event()

    def slow_build(conn, store=True):
        release.wait(5)
        return pd.DataFrame({"v": ["pre-upload"]})

    monkeypatch.setattr(td, "_load_df_locked", slow_build)
    monkeypatch.setattr("backend.app.core.database.get_connection", lambda: type("C", (), {"close": lambda self: None})())
    td._CACHE.update(df=pd.DataFrame({"v": ["old"]}), ts=0.0, gen=0)
    td.load_df(None)                          # starts the background rebuild
    td.invalidate_cache()                     # an upload lands meanwhile
    release.set()
    for _ in range(50):
        if not td._LOAD_LOCK.locked():
            break
        time.sleep(0.05)
    assert td._CACHE["df"] is None            # the pre-upload frame was not stored
    td._CACHE.update(df=None, ts=0.0, gen=0)
