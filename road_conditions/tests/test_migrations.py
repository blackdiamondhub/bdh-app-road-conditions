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
NEW_COLUMNS = {"road_conditions_trip": {"route_key", "backfill_key", "backfill_gen", "typical_drive_s",
                                        "sections_key"},
               # 0.3.0b2: the parser version a snapshot was read with (older ones count as no read).
               "road_conditions_feedsnapshot": {"parser"}}
# 0.2 may add step durations to a stored route, and nothing else (compared without them).
TIMING_KEYS = ("duration", "durations")


def _untimed(value):
    route = json.loads(value) if isinstance(value, str) else value
    if not isinstance(route, dict):
        return route
    route = {k: v for k, v in route.items() if k not in TIMING_KEYS}
    route["steps"] = [{k: v for k, v in s.items() if k not in TIMING_KEYS} for s in route.get("steps", [])]
    return route


def _route(row):
    return json.loads(row["route"]) if isinstance(row["route"], str) else row["route"]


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
                if table == "road_conditions_trip":
                    self.assertEqual(_untimed(g["route"]), _untimed(r["route"]), "route changed beyond timings")
                    g, r = dict(g, route=None), dict(r, route=None)
                self.assertEqual({c: g[c] for c in r}, r, table)

    def test_upgrade_times_stored_routes_without_the_network(self):
        new = {t["name"]: t for t in self.runs("latest")[0]["road_conditions_trip"]}
        old = {t["name"]: t for t in self.runs("old")[0]["road_conditions_trip"]}
        seed = next(n for n in new if n not in ("Custom", "Cached", "Airdrie"))
        self.assertNotIn("durations", _route(old[seed]))
        # The bundled trip gets the bundled durations; the cached one its cached answer's.
        for name in (seed, "Cached"):
            route = _route(new[name])
            self.assertEqual(route["durations"], "ok", name)
            self.assertTrue(all(s["duration"] > 0 for s in route["steps"]), name)
            self.assertEqual(len(new[name]["route_key"]), 64)
            self.assertIsNone(new[name]["backfill_key"])
            self.assertEqual(new[name]["revision"], old[name]["revision"], "no revision bump")
        # No seed, no matching cache: pending, for the worker's one try.
        self.assertEqual(_route(new["Custom"])["durations"], "pending")
        self.assertIsNone(new["Custom"]["backfill_key"])

    def test_upgrade_ignores_a_cached_answer_for_another_route(self):
        """Same waypoints, but the stored route isn't the cached one: no durations borrowed."""
        from road_conditions import durations as D
        import gzip
        from road_conditions import segments

        body = json.load(gzip.open(Path(__file__).parent / "fixtures" / "osrm_pullman.json.gz"))
        fresh = segments.route_from_osrm(body)
        other = dict(fresh, steps=[dict(s, name=s["name"] + "x") for s in fresh["steps"]])
        self.assertFalse(D.same_route(other, fresh))
        self.assertTrue(D.same_route(fresh, fresh))

    def test_upgrade_drops_only_the_supercharger_rows(self):
        old, new = self.runs("old")[0], self.runs("latest")[0]
        keys = lambda d, t: sorted(r["key"] for r in d[t])  # noqa: E731
        self.assertIn(DROPPED_KEY, keys(old, "road_conditions_feedsnapshot"))
        self.assertIn(DROPPED_KEY, keys(old, "road_conditions_providercheck"))
        self.assertEqual(keys(new, "road_conditions_feedsnapshot"), ["border.cbp", "drivebc.events"])
        self.assertEqual(keys(new, "road_conditions_providercheck"), ["drivebc.events", "wsdot.alerts"])
        self.assert_kept(old, new, drop=True)
        # Snapshots stored before parser stamps were read with parser 1 (so a feed whose parser
        # moved on, like 0.3.0b2's winter roads, treats them as no read).
        self.assertEqual({r["parser"] for r in new["road_conditions_feedsnapshot"]}, {1})
        self.assertIn("Custom", [t["name"] for t in new["road_conditions_trip"]])
        self.assertEqual(len(new["road_conditions_camimage"]), 1)
        self.assertEqual(len(new["road_conditions_httpcache"]), 2)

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
        for table in ("road_conditions_camimage", "road_conditions_httpcache",
                      "road_conditions_routedraft", "road_conditions_corridor"):
            self.assertEqual(after[table], before[table], table)
        # Trips: only the re-cut (sections, their key, a revision bump) may change; routes never.
        old = {t["id"]: t for t in before["road_conditions_trip"]}
        for t in after["road_conditions_trip"]:
            o = old[t["id"]]
            same = {"sections", "sections_key", "revision", "updated_at"}
            self.assertEqual({k: v for k, v in t.items() if k not in same},
                             {k: v for k, v in o.items() if k not in same}, t["name"])
        self.assertEqual(snaps["drivebc.events"],
                         next(r for r in before["road_conditions_feedsnapshot"] if r["key"] == "drivebc.events"))

    def test_upgrade_then_start_recuts_a_trip_saved_by_0_2_0b7(self):
        """Stefan's Airdrie trip, saved by 0.2.0b7 (BC, then "End of coverage"), gains Alberta on the
        first start of 0.3 with no rebuild; the bundled trip keeps its hand-checked sections."""
        from road_conditions import segments

        key = segments.sections_key()
        old = {t["name"]: t for t in self.runs("old")[0]["road_conditions_trip"]}
        latest = {t["name"]: t for t in self.runs("latest")[-1]["road_conditions_trip"]}
        new = {t["name"]: t for t in self.runs("start")[0]["road_conditions_trip"]}
        self.assertEqual(latest["Airdrie"]["sections_key"], "", "the migration itself does no re-cut")
        was, now = json.loads(old["Airdrie"]["sections"]), json.loads(new["Airdrie"]["sections"])
        self.assertIn("End of coverage", {s["to"] for s in was})
        self.assertNotIn("AB", {s["region"] for s in was})
        self.assertIn("AB", {s["region"] for s in now})
        self.assertIn("BC/AB border", {s["to"] for s in now})
        self.assertNotIn("End of coverage", {s["to"] for s in now} | {s["from"] for s in now})
        self.assertEqual(now[-1]["to"], "Airdrie")
        self.assertEqual(new["Airdrie"]["sections_key"], key)
        self.assertEqual(new["Airdrie"]["revision"], latest["Airdrie"]["revision"] + 1)
        self.assertEqual(new["Airdrie"]["route"], latest["Airdrie"]["route"])
        seed = next(n for n in new if n not in ("Custom", "Cached", "Airdrie"))
        self.assertEqual(new[seed]["sections"], latest[seed]["sections"])
        self.assertEqual(new[seed]["revision"], latest[seed]["revision"])
        self.assertEqual(new[seed]["sections_key"], key)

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
            t = p.read_text(encoding="utf-8", errors="replace").lower().replace("0003_drop_superchargers", "")
            for word in ("supercharg", "ijson", "charger"):
                if word in t:
                    hits.append(f"{p.name}: {word}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
