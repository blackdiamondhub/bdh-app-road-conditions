"""Start-up ordering: the poller must not touch the database before the runtime's migrate is done.

The SDK runtime calls ``django.setup()`` (our ``AppConfig.ready`` starts the poller) and then
runs ``migrate`` in the same process. On a new data volume every new SQLite connection switches
the file to WAL; two connections doing that at once can fail either one at once with "database is
locked", busy timeout or not, and when the loser is migrate the app never starts (0.3.0b2 image
smoke). These tests run the real start-up in fresh processes on new database files with the
runtime's SQLite options, and pin the order and the fact that no read holds a transaction or a
write lock across its fetch.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

PKG_PARENT = Path(__file__).resolve().parents[2]
LOOPS = int(os.environ.get("RC_STARTUP_LOOPS", "10"))
# The runtime's database options (bdh_sdk.runtime.settings).
RUNTIME_OPTIONS = {"init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
                   "transaction_mode": "IMMEDIATE"}


class StartupOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.runs = []
        for i in range(LOOPS):
            d = Path(cls.tmp.name) / f"run{i}"
            d.mkdir()
            db = d / "app.sqlite3"
            (d / "rc_startup_settings.py").write_text(
                "SECRET_KEY = 'startup-probe'\n"
                "INSTALLED_APPS = ['road_conditions']\n"
                "USE_TZ = True\nDEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'\n"
                f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(db)!r}, "
                f"'OPTIONS': {RUNTIME_OPTIONS!r}}}}}\n")
            env = {k: v for k, v in os.environ.items() if k != "BDH_ROAD_CONDITIONS_WORKER"}
            env.update(DJANGO_SETTINGS_MODULE="rc_startup_settings",
                       PYTHONPATH=os.pathsep.join([str(d), str(PKG_PARENT), os.environ.get("PYTHONPATH", "")]))
            r = subprocess.run([sys.executable, "-m", "road_conditions.tests.startup_probe", str(db)], env=env,
                               cwd=d, capture_output=True, text=True, timeout=120)
            cls.runs.append((r.returncode, r.stdout, r.stderr))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def each(self):
        """Every run's record, after checking the process itself went well."""
        recs = []
        for i, (code, out, err) in enumerate(self.runs):
            self.assertEqual(code, 0, f"run {i}: {err[-3000:]}")
            self.assertNotIn("database is locked", err, f"run {i}")
            recs.append((i, json.loads(out)))
        return recs

    def test_migrate_never_fails(self):
        for _, rec in self.each():
            self.assertIsNone(rec["migrate_error"])
            self.assertIsNotNone(rec["migrated_at"])

    def test_the_poller_opens_no_connection_before_migrate_is_done(self):
        for i, rec in self.each():
            early = [c for c in rec["connects"] if c[0] != "MainThread" and c[1] < rec["migrated_at"]]
            self.assertEqual(early, [], f"run {i}: a worker thread connected while migrate ran")

    def test_the_poller_then_starts_and_reads_every_free_feed(self):
        from road_conditions.providers import FEEDS

        free = {k for k, f in FEEDS.items() if not f.needs_key}
        for _, rec in self.each():
            self.assertTrue(rec["ticked"])
            self.assertTrue(any(c[0] == "rc-poller" for c in rec["connects"]), "the poller used the database")
            self.assertEqual({f["key"] for f in rec["fetches"]}, free)

    def test_no_read_holds_a_transaction_or_write_lock_over_its_fetch(self):
        for _, rec in self.each():
            self.assertTrue(rec["fetches"])
            for f in rec["fetches"]:
                self.assertEqual((f["atomic"], f["in_transaction"], f["write_locked"]), (False, False, False), f)


class MigrateGateTests(unittest.TestCase):
    """The gate itself, without a database."""

    def setUp(self):
        from road_conditions import worker

        self.W = worker
        self.was = worker._migrated.is_set()
        worker._migrated.clear()

    def tearDown(self):
        if self.was:
            self.W._migrated.set()

    def test_runtime_process_is_the_one_that_migrates(self):
        W = self.W
        self.assertTrue(W.runs_migrate(["/usr/lib/python3/site-packages/bdh_sdk/runtime/__main__.py"]))
        self.assertTrue(W.runs_migrate(["C:\\py\\bdh_sdk\\runtime\\__main__.py"]))
        for argv in (["/app/.venv/bin/daphne", "x"], ["manage.py", "runserver", "--noreload"], []):
            self.assertFalse(W.runs_migrate(argv), argv)

    def test_waits_for_post_migrate_without_touching_the_database(self):
        W = self.W
        done = threading.Event()
        with mock.patch.object(W, "schema_ready", side_effect=AssertionError("touched the database")), \
                mock.patch.object(W, "close_old_connections", side_effect=AssertionError("touched the database")):
            t = threading.Thread(target=lambda: (W.wait_until_migrated(True), done.set()))
            t.start()
            time.sleep(0.2)
            self.assertFalse(done.is_set(), "went on before migrate finished")
            W.migrated()
            t.join(5)
        self.assertTrue(done.is_set())

    def test_a_slow_migrate_is_waited_for_with_warnings_and_no_connection(self):
        """post_migrate comes well after the warning threshold: the poller warns, keeps waiting and
        opens no connection; after the signal it goes on and does use the database."""
        from django.db import connection
        from django.db.backends.base.base import BaseDatabaseWrapper

        W = self.W
        signalled = threading.Event()
        uses, proceeded = [], threading.Event()
        real_ensure = BaseDatabaseWrapper.ensure_connection

        def ensure(db):
            if threading.current_thread().name == "rc-poller-test":
                uses.append(signalled.is_set())
            return real_ensure(db)

        def upgrade():                       # the poller's first step after the gate touches the DB
            connection.ensure_connection()
            proceeded.set()
            return []

        class Stop(BaseException):
            pass

        wake = types.SimpleNamespace(clear=mock.Mock(side_effect=Stop), wait=mock.Mock(), set=mock.Mock())

        def run():
            try:
                W._loop(after_migrate=True)
            except Stop:
                pass
            finally:
                connection.close()

        with mock.patch.object(W, "MIGRATE_WAIT", 0.05), mock.patch.object(W, "_wake", wake), \
                mock.patch.object(BaseDatabaseWrapper, "ensure_connection", ensure), \
                mock.patch("road_conditions.store.upgrade_sections", upgrade), \
                self.assertLogs("road_conditions.worker", "WARNING") as logs:
            t = threading.Thread(target=run, name="rc-poller-test", daemon=True)
            t.start()
            time.sleep(0.4)                  # eight thresholds go by without the signal
            self.assertTrue(t.is_alive(), "the poller gave up waiting")
            self.assertFalse(proceeded.is_set(), "went on before migrate finished")
            self.assertEqual(uses, [], "opened a connection before post_migrate")
            signalled.set()
            W.migrated()
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertTrue(proceeded.is_set(), "never went on after post_migrate")
        self.assertTrue(uses and all(uses), uses)                  # the detector saw the real use
        self.assertGreaterEqual(sum("still waiting" in m for m in logs.output), 2, logs.output)

    def test_other_servers_check_the_schema(self):
        W = self.W
        with mock.patch.object(W, "wait_for_schema") as schema:
            W.wait_until_migrated(False)
        schema.assert_called_once_with()

    def test_maybe_start_gates_on_migrate_only_in_the_runtime(self):
        W = self.W
        for argv, gate in ((["/x/bdh_sdk/runtime/__main__.py"], True), (["/app/.venv/bin/daphne"], False)):
            with mock.patch.object(sys, "argv", argv), mock.patch.object(W, "start") as start, \
                    mock.patch.dict(os.environ, {"BDH_ROAD_CONDITIONS_WORKER": "1"}):
                self.assertTrue(W.maybe_start())
            start.assert_called_once_with(after_migrate=gate)

    def test_ready_wires_post_migrate_to_the_gate(self):
        # Checked in the registry, not by sending post_migrate (other apps' receivers would run too);
        # the start-up probe above proves the wiring end to end.
        from django.apps import apps
        from django.db.models.signals import post_migrate

        cfg = apps.get_app_config("road_conditions")
        self.assertIn(("road_conditions.worker.migrated", id(cfg)), [r[0] for r in post_migrate.receivers])
        self.W.migrated(sender=cfg, app_config=cfg)
        self.assertTrue(self.W._migrated.is_set())


class RuntimeContractTests(unittest.TestCase):
    """The gate relies on the SDK runtime running setup, then migrate, in this process, before serving."""

    def test_runtime_main_sets_up_then_migrates_then_serves(self):
        try:
            import bdh_sdk.runtime as rt
        except ImportError:  # pragma: no cover - the SDK is always installed next to the app
            self.skipTest("bdh_sdk.runtime not installed")
        calls = []
        uv = types.SimpleNamespace(run=lambda *a, **k: calls.append("serve"))
        from bdh_sdk import logredact

        with mock.patch.object(rt, "app_spec", return_value=types.SimpleNamespace(headless=False)), \
                mock.patch.object(rt, "setup", side_effect=lambda: calls.append("setup")), \
                mock.patch.object(logredact, "uvicorn_log_config", return_value={}), \
                mock.patch("django.core.management.call_command",
                           side_effect=lambda name, *a, **k: calls.append(name)), \
                mock.patch.dict(sys.modules, {"uvicorn": uv}):
            rt.main()
        self.assertEqual(calls, ["setup", "migrate", "serve"])


if __name__ == "__main__":
    unittest.main()
