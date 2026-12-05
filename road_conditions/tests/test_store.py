"""Store and worker: trip revisions, corridor-pinned snapshots, the races the reviewer listed, redaction."""
from __future__ import annotations

import logging
from datetime import timedelta
from unittest import mock

from django.test import TestCase

from road_conditions import store, worker
from road_conditions.models import Corridor, FeedSnapshot, ProviderCheck, Trip
from road_conditions.providers import FEEDS, ProviderError
from road_conditions.providers.base import Feed

from .helpers import CAPTURED, feed_data

SENTINEL = "SENTINEL-c0de-9f2e"


def _fields(**kw):
    f = store.seed_fields()
    f.update(kw)
    return f


class SeedTests(TestCase):
    def test_migration_seeds_sumas_trip_and_corridor(self):
        trips = store.trips()
        self.assertEqual(len(trips), 1)
        t = trips[0]
        self.assertEqual(t.crossing, "sumas")
        self.assertTrue(t.shown_first)
        self.assertEqual(t.route_source, "bundled")
        self.assertEqual(len(t.sections), 6)
        rev, bbox = store.corridor()
        self.assertEqual(rev, 1)
        # Padded bbox covers Sun Peaks and the Sumas crossing.
        self.assertLess(bbox[0], -122.2649)
        self.assertGreater(bbox[2], -119.88599)
        self.assertLess(bbox[1], 49.002)
        self.assertGreater(bbox[3], 50.88369)

    def test_trip_dict_speaks_the_crossing_end(self):
        d = store.trip_dict(store.trips()[0])
        self.assertIn("border", d["dest"].lower())


class RevisionTests(TestCase):
    def setUp(self):
        self.trip = store.trips()[0]

    def test_second_save_from_same_revision_is_refused(self):
        base = self.trip.revision
        store.commit_trip(self.trip.pk, base, {"name": "First editor"})
        with self.assertRaises(store.StaleRevision):
            store.commit_trip(self.trip.pk, base, {"name": "Second editor"})
        self.assertEqual(store.get_trip(self.trip.pk).name, "First editor")

    def test_every_edit_bumps_trip_and_corridor_revision(self):
        rev0, _ = store.corridor()
        t = store.commit_trip(self.trip.pk, self.trip.revision, {"name": "Renamed"})
        self.assertEqual(t.revision, self.trip.revision + 1)
        self.assertEqual(store.corridor()[0], rev0 + 1)

    def test_delete_with_stale_revision_is_refused(self):
        store.commit_trip(self.trip.pk, self.trip.revision, {"name": "Edited"})
        with self.assertRaises(store.StaleRevision):
            store.delete_trip(self.trip.pk, self.trip.revision)
        self.assertTrue(Trip.objects.filter(pk=self.trip.pk).exists())

    def test_delete_promotes_another_trip_to_shown_first(self):
        other = store.commit_trip(None, None, _fields(name="Other", shown_first=False, position=1))
        store.delete_trip(self.trip.pk, self.trip.revision)
        self.assertTrue(store.get_trip(other.pk).shown_first)

    def test_one_shown_first(self):
        other = store.commit_trip(None, None, _fields(name="Other", shown_first=True, position=1))
        self.assertEqual(list(Trip.objects.filter(shown_first=True).values_list("pk", flat=True)), [other.pk])

    def test_reorder_refuses_whole_move_on_stale_revision(self):
        other = store.commit_trip(None, None, _fields(name="Other", shown_first=False, position=1))
        t = store.get_trip(self.trip.pk)
        with self.assertRaises(store.StaleRevision):
            store.reorder([(other.pk, other.revision), (t.pk, t.revision - 1)])
        self.assertEqual(store.get_trip(other.pk).position, 1)


class SnapshotTests(TestCase):
    def setUp(self):
        store._snap_cache.clear()
        store._match_cache.clear()
        store.forget_secret_cache()

    def test_older_corridor_never_replaces_newer(self):
        self.assertTrue(store.save_snapshot("drivebc.events", {"records": [1]}, CAPTURED, 2, None))
        later = CAPTURED + timedelta(minutes=5)
        self.assertFalse(store.save_snapshot("drivebc.events", {"records": [0]}, later, 1, None))
        self.assertEqual(store._snapshot("drivebc.events")[2], {"records": [1]})

    def test_same_corridor_needs_a_newer_check(self):
        store.save_snapshot("border.cbp", {"records": [1]}, CAPTURED, 1, None)
        self.assertFalse(store.save_snapshot("border.cbp", {"records": [2]}, CAPTURED, 1, None))
        self.assertTrue(store.save_snapshot("border.cbp", {"records": [3]}, CAPTURED + timedelta(seconds=1), 1, None))

    def test_snapshot_survives_a_cold_cache(self):
        store.save_snapshot("border.cbp", {"records": ["x"]}, CAPTURED, 1, None)
        store._snap_cache.clear()
        self.assertEqual(store._snapshot("border.cbp")[2], {"records": ["x"]})

    def test_unreadable_payload_counts_as_missing(self):
        store.save_snapshot("border.cbp", {"records": []}, CAPTURED, 1, None)
        FeedSnapshot.objects.filter(key="border.cbp").update(payload=b"garbage")
        store._snap_cache.clear()
        self.assertIsNone(store._snapshot("border.cbp"))


class _FakeFeed:
    """Swaps one FEEDS entry for a fetch the test controls."""

    def __init__(self, key, fetch):
        self.key, self.fetch = key, fetch

    def __enter__(self):
        self.old = FEEDS[self.key]
        o = self.old
        FEEDS[self.key] = Feed(o.key, o.provider, o.label, o.interval_s, o.stale_s, self.fetch, o.needs_key, o.corridor)
        return self

    def __exit__(self, *exc):
        FEEDS[self.key] = self.old


class RaceTests(TestCase):
    """A refresh that straddles a trip edit can't become current for the new corridor."""

    def setUp(self):
        store._snap_cache.clear()
        store._match_cache.clear()
        store.forget_secret_cache()
        self.trip = store.trips()[0]
        self.events = feed_data()["drivebc.events"]

    def test_inflight_refresh_with_old_corridor_is_ignored_then_replaced(self):
        def edit_during_fetch(ctx):
            # The admin saves the trip while this read is in flight.
            t = store.get_trip(self.trip.pk)
            store.commit_trip(t.pk, t.revision, {"name": "Edited mid-read"})
            return self.events

        rev_before = store.corridor()[0]
        with _FakeFeed("drivebc.events", edit_during_fetch):
            worker.run_feed("drivebc.events", http=None, now=CAPTURED)
        self.assertEqual(FeedSnapshot.objects.get(key="drivebc.events").corridor_rev, rev_before)
        data, meta, outdated = store.load_feeds()
        self.assertIn("drivebc.events", outdated)
        self.assertIsNone(meta["drivebc.events"]["checked_at"])
        st = store.trip_state(store.get_trip(self.trip.pk), "fwd", CAPTURED, loaded=(data, meta, outdated))
        self.assertEqual(st["state"], "checking")

        # The next read is for the new corridor and becomes current.
        with _FakeFeed("drivebc.events", lambda ctx: self.events):
            worker.run_feed("drivebc.events", http=None, now=CAPTURED + timedelta(minutes=1))
        data, meta, outdated = store.load_feeds()
        self.assertNotIn("drivebc.events", outdated)
        self.assertIsNotNone(meta["drivebc.events"]["checked_at"])

    def test_delete_during_refresh(self):
        def delete_during_fetch(ctx):
            t = store.get_trip(self.trip.pk)
            store.delete_trip(t.pk, t.revision)
            return self.events

        with _FakeFeed("drivebc.events", delete_during_fetch):
            worker.run_feed("drivebc.events", http=None, now=CAPTURED)
        self.assertEqual(store.trips(), [])
        data, meta, outdated = store.load_feeds()
        self.assertIn("drivebc.events", outdated)

    def test_non_corridor_feed_survives_trip_edit(self):
        with _FakeFeed("border.cbp", lambda ctx: feed_data()["border.cbp"]):
            worker.run_feed("border.cbp", http=None, now=CAPTURED)
        store.commit_trip(self.trip.pk, self.trip.revision, {"name": "Edited"})
        _, meta, outdated = store.load_feeds()
        self.assertNotIn("border.cbp", outdated)
        self.assertIsNotNone(meta["border.cbp"]["checked_at"])

    def test_matched_cache_follows_trip_revision(self):
        data, meta, _ = store.load_feeds()
        a = store.matched(self.trip, data, meta)
        t2 = store.commit_trip(self.trip.pk, self.trip.revision, {"name": "Edited"})
        self.assertIsNot(store.matched(t2, data, meta), a)


class WorkerTests(TestCase):
    def setUp(self):
        store._snap_cache.clear()
        store.forget_secret_cache()

    def test_should_start(self):
        self.assertTrue(worker.should_start(["/usr/lib/python3/site-packages/bdh_sdk/runtime/__main__.py"]))
        self.assertTrue(worker.should_start(["/app/.venv/bin/daphne", "x"]))
        self.assertFalse(worker.should_start(["manage.py", "test"]))
        self.assertFalse(worker.should_start(["manage.py", "migrate"]))
        with mock.patch.dict("os.environ", {"BDH_ROAD_CONDITIONS_WORKER": "0"}):
            self.assertFalse(worker.should_start(["/x/bdh_sdk/runtime/__main__.py"]))

    def test_poller_waits_for_migrations(self):
        # The runtime starts the app before it migrates: the first tick must not hit missing tables.
        self.assertTrue(worker.schema_ready())
        answers, naps = iter([False, False, True]), []
        worker.wait_for_schema(sleep=naps.append, ready=lambda: next(answers))
        self.assertEqual(naps, [worker.SCHEMA_POLL] * 2)
        with mock.patch("django.db.migrations.executor.MigrationExecutor.migration_plan", return_value=[("x", 0)]):
            self.assertFalse(worker.schema_ready())

    def test_failure_backs_off_and_keeps_last_good(self):
        store.save_snapshot("border.cbp", {"records": ["good"]}, CAPTURED, 1, None)

        def boom(ctx):
            raise ProviderError("border.cbp", "HTTP 503")

        with _FakeFeed("border.cbp", boom):
            self.assertFalse(worker.run_feed("border.cbp", http=None, now=CAPTURED + timedelta(minutes=5)))
        chk = ProviderCheck.objects.get(key="border.cbp")
        self.assertFalse(chk.ok)
        self.assertEqual(chk.failures, 1)
        self.assertGreater(chk.next_at, chk.checked_at)
        self.assertEqual(store._snapshot("border.cbp")[2], {"records": ["good"]})

    def test_parser_bug_is_a_failed_read(self):
        def bug(ctx):
            raise KeyError("Value")

        with _FakeFeed("border.cbsa", bug):
            self.assertFalse(worker.run_feed("border.cbsa", http=None, now=CAPTURED))
        self.assertEqual(ProviderCheck.objects.get(key="border.cbsa").error, "KeyError in the parser")

    def test_wsdot_feed_skipped_without_code(self):
        called = []
        with mock.patch("bdh_sdk.secrets.get", return_value=""), \
                _FakeFeed("wsdot.alerts", lambda ctx: called.append(1)):
            self.assertFalse(worker.run_feed("wsdot.alerts", http=None, now=CAPTURED))
        self.assertEqual(called, [])

    def test_wsdot_code_never_reaches_errors_or_logs(self):
        """Whatever the failure, the stored error and the log carry no part of the access code."""

        def leaky(ctx):
            code = ctx.secrets["wsdot_access_code"]
            raise ValueError(f"https://wsdot.wa.gov/x?AccessCode={code}")

        def provider_leaky(ctx):
            code = ctx.secrets["wsdot_access_code"]
            ctx.http.fetch("wsdot.alerts", f"https://wsdot.wa.gov/x?AccessCode={code}")

        class FailingSession:
            headers = {}

            def get(self, url, **kw):
                raise OSError(f"connection to {url} failed")

        from road_conditions.providers import Http

        for fn in (leaky, provider_leaky):
            store.forget_secret_cache()
            with self.subTest(fn=fn.__name__), \
                    mock.patch("bdh_sdk.secrets.get", return_value=SENTINEL), \
                    _FakeFeed("wsdot.alerts", fn), \
                    self.assertLogs("road_conditions", level=logging.DEBUG) as logs:
                logging.getLogger("road_conditions").debug("start")
                worker.run_feed("wsdot.alerts", http=Http(session=FailingSession()), now=CAPTURED)
            error = ProviderCheck.objects.get(key="wsdot.alerts").error
            self.assertNotIn(SENTINEL, error)
            self.assertNotIn(SENTINEL, "\n".join(logs.output))
