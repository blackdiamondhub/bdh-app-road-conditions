"""Start the app the way the SDK runtime does, in its own process, and record what touches the database.

``python -m road_conditions.tests.startup_probe <db file>`` with ``DJANGO_SETTINGS_MODULE``
pointing at settings that copy the runtime's SQLite options (WAL ``init_command``, IMMEDIATE
transactions) for a new database file. Like ``bdh_sdk.runtime.main`` it calls ``django.setup()``
(which starts the poller from ``AppConfig.ready``) and then ``migrate`` in the same process. The
poller then runs its real start-up and first tick, with every feed stubbed (no network).

Prints JSON:
  migrate_error   the migrate exception, or null
  migrated_at     when post_migrate was sent (monotonic seconds)
  connects        [[thread name, monotonic seconds], ...]: every new database connection
  fetches         per stubbed fetch: the thread, and whether a transaction or write lock was held
  ticked          the poller reached its first tick
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time

import django

LEAD_IN = 0.3   # seconds between setup and migrate: an eager poller would have connected by then


def main(db_file):
    rec = {"migrate_error": None, "migrated_at": None, "connects": [], "fetches": [], "ticked": False}
    lock = threading.Lock()

    from django.db.backends.sqlite3 import base

    real_connect = base.DatabaseWrapper.get_new_connection

    def connect(self, params):
        with lock:
            rec["connects"].append([threading.current_thread().name, time.monotonic()])
        return real_connect(self, params)

    base.DatabaseWrapper.get_new_connection = connect

    from django.db.models.signals import post_migrate

    def migrated(**kw):
        if rec["migrated_at"] is None:
            rec["migrated_at"] = time.monotonic()

    post_migrate.connect(migrated, weak=False)       # before the app's receiver: sent first

    # The runtime's argv: worker.should_start and worker.runs_migrate see the real server process.
    sys.argv = ["/usr/local/lib/python3/site-packages/bdh_sdk/runtime/__main__.py"]
    django.setup()               # AppConfig.ready starts the poller here, as in the runtime
    # The poller is now running but can't tick before the schema exists (old code) or before
    # post_migrate (new code), so the stubs below are in place before any tick. Names are looked
    # up at call time.
    from road_conditions import worker as W

    ticked = threading.Event()
    real_tick = W._tick

    def tick():
        try:
            real_tick()
        finally:
            ticked.set()

    W._tick, W.backfill = tick, (lambda http: 0)
    from road_conditions import camproxy

    camproxy.sweep = lambda *a, **k: None

    from road_conditions.providers import FEEDS

    def stub(key):
        def fetch(ctx):
            from django.db import connection

            raw = connection.connection
            # A write lock held by any connection, in any thread, would block this.
            other = sqlite3.connect(db_file, timeout=0, isolation_level=None)
            try:
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
                write_locked = False
            except sqlite3.OperationalError:
                write_locked = True
            finally:
                other.close()
            with lock:
                rec["fetches"].append({"key": key, "thread": threading.current_thread().name,
                                       "atomic": connection.in_atomic_block,
                                       "in_transaction": bool(raw is not None and raw.in_transaction),
                                       "write_locked": write_locked})
            return {"records": []}
        return fetch

    import dataclasses

    for key, o in list(FEEDS.items()):
        FEEDS[key] = dataclasses.replace(o, fetch=stub(key))

    from concurrent.futures import ThreadPoolExecutor

    W._pool = ThreadPoolExecutor(1, thread_name_prefix="rc-feed")   # one read at a time: a clean lock check
    time.sleep(LEAD_IN)
    from django.core.management import call_command

    try:
        call_command("migrate", interactive=False, verbosity=0)
    except Exception as exc:  # noqa: BLE001 - reported, the test fails on it
        rec["migrate_error"] = f"{type(exc).__name__}: {exc}"
    if rec["migrate_error"] is None:
        ticked.wait(30)
        W._pool.shutdown(wait=True)
    rec["ticked"] = ticked.is_set()
    json.dump(rec, sys.stdout)


if __name__ == "__main__":
    os.environ.pop("BDH_ROAD_CONDITIONS_WORKER", None)
    main(sys.argv[1])
