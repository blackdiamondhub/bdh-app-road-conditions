"""The real 0.1.x → 0.2 upgrade, rollback and start, on a file-backed SQLite.

Each step runs ``migration_probe`` in a fresh process (as the runtime starts
the app), against one database file, and compares every app table row by row.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PKG_PARENT = Path(__file__).resolve().parents[2]   # the dir holding the road_conditions package
ROOT = PKG_PARENT                                  # the repo root when run from a checkout
DROPPED_KEY = "superchargers"
# Columns 0.2 adds. Only these may differ on rows that existed before the upgrade.
NEW_COLUMNS = {}


class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        # Self-contained settings, so the test runs from a checkout or an installed wheel alike.
        (d / "rc_probe_settings.py").write_text(
            "SECRET_KEY = 'migration-probe'\n"
            "INSTALLED_APPS = ['road_conditions']\n"
            "USE_TZ = True\nDEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'\n"
            f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(d / 'app.sqlite3')!r}}}}}\n")
        cls.env = dict(os.environ, DJANGO_SETTINGS_MODULE="rc_probe_settings",
                       PYTHONPATH=os.pathsep.join([str(d), str(PKG_PARENT), os.environ.get("PYTHONPATH", "")]),
                       BDH_ROAD_CONDITIONS_WORKER="0")
        cls._runs = []
        for name in ("old", "latest", "back", "latest", "start"):
            cls._runs.append((name, cls.step(name)))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def step(cls, name):
        r = subprocess.run([sys.executable, "-m", "road_conditions.tests.migration_probe", name], env=cls.env,
                           cwd=cls.tmp.name, capture_output=True, text=True, timeout=120)
        if r.returncode:
            raise AssertionError(f"probe {name} failed:\n{r.stderr[-3000:]}")
        return json.loads(r.stdout)

    def runs(self, name):
        return [d for n, d in self._runs if n == name]

    def assert_kept(self, before, after, drop=False):
        """Every table in ``before`` survives in ``after``, value for value, except the dropped feed's rows."""
        for table, rows in before.items():
            self.assertIn(table, after)
            if drop and table in ("road_conditions_feedsnapshot", "road_conditions_providercheck"):
                rows = [r for r in rows if r["key"] != DROPPED_KEY]
            got = {r["id"]: r for r in after[table]}
            for r in rows:
                self.assertIn(r["id"], got, (table, r))
                g = got[r["id"]]
                extra = set(g) - set(r)
                self.assertLessEqual(extra, NEW_COLUMNS.get(table, set()), (table, extra))
                self.assertEqual({c: g[c] for c in r}, r, table)

    def test_upgrade_drops_only_the_supercharger_rows(self):
        old, new = self.runs("old")[0], self.runs("latest")[0]
        keys = lambda d, t: sorted(r["key"] for r in d[t])  # noqa: E731
        self.assertIn(DROPPED_KEY, keys(old, "road_conditions_feedsnapshot"))
        self.assertIn(DROPPED_KEY, keys(old, "road_conditions_providercheck"))
        self.assertEqual(keys(new, "road_conditions_feedsnapshot"), ["border.cbp", "drivebc.events"])
        self.assertEqual(keys(new, "road_conditions_providercheck"), ["drivebc.events", "wsdot.alerts"])
        self.assert_kept(old, new, drop=True)
        self.assertEqual([t["name"] for t in new["road_conditions_trip"]][1], "Custom")
        self.assertEqual(len(new["road_conditions_camimage"]), 1)
        self.assertEqual(len(new["road_conditions_httpcache"]), 1)

    def test_rollback_keeps_everything_and_upgrade_again_is_idempotent(self):
        first, again = self.runs("latest")
        back = self.runs("back")[0]
        self.assert_kept(first, again)
        self.assertEqual(first, again)
        # The rollback keeps every row (reverse is a no-op); 0.2's columns go away with their schema.
        for table, rows in back.items():
            self.assertEqual([r["id"] for r in rows], [r["id"] for r in first[table]], table)
        self.assert_kept(back, first)

    def test_start_after_upgrade_reads_a_feed_and_keeps_the_rest(self):
        before, after = self.runs("latest")[-1], self.runs("start")[0]
        snaps = {r["key"]: r for r in after["road_conditions_feedsnapshot"]}
        self.assertNotEqual(snaps["border.cbp"]["checked_at"],
                            next(r for r in before["road_conditions_feedsnapshot"] if r["key"] == "border.cbp")
                            ["checked_at"])
        for table in ("road_conditions_trip", "road_conditions_camimage", "road_conditions_httpcache",
                      "road_conditions_routedraft", "road_conditions_corridor"):
            self.assertEqual(after[table], before[table], table)
        self.assertEqual(snaps["drivebc.events"],
                         next(r for r in before["road_conditions_feedsnapshot"] if r["key"] == "drivebc.events"))

    def test_no_compaction_anywhere(self):
        src = Path(__file__).resolve().parents[1]
        hits = [p.name for p in src.rglob("*.py") if "tests" not in p.parts
                and "vacuum" in p.read_text(encoding="utf-8").lower()]
        self.assertEqual(hits, [])


class RemovedFeedTests(unittest.TestCase):
    def test_nothing_mentions_the_dropped_feed(self):
        pkg = Path(__file__).resolve().parents[1]
        files = [p for p in pkg.rglob("*") if p.is_file() and "tests" not in p.relative_to(pkg).parts
                 and p.suffix in (".py", ".html", ".js", ".css", ".json", ".tsv")]
        files += [ROOT / "pyproject.toml", ROOT / "README.md", ROOT / ".github/workflows/feed-check.yml"]
        hits = []
        for p in files:
            if not p.exists():
                continue
            if p.name == "0003_drop_superchargers.py":
                continue
            t = p.read_text(encoding="utf-8", errors="replace").lower()
            for word in ("supercharg", "ijson", "charger"):
                if word in t:
                    hits.append(f"{p.name}: {word}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
