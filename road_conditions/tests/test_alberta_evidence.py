"""What a keyed, multi-feed provider's evidence may and may not say (511 Alberta, WSDOT).

The class of bug: a section called Open, or given a drive time, on evidence that isn't there, or a
current warning dropped because some other feed is late. Each rule is held through the page, the
state and voice, in both directions:

1. Winter road reports are a closure source. No current read (never read, a snapshot from an older
   corridor revision) or a matched "No Report" is no evidence: the stretch is Unknown, never Open,
   and the trip has no number.
2. A current Closed or Travel Not Recommended is relayed on its own two clocks while the events feed
   is down or stale. Travel Not Recommended takes the row's minutes like a closure. A lapsed one
   (report age or feed liveness) drives nothing.
3. A refusal is provider-wide: any one keyed feed refusing makes the provider's rows Unknown, the
   key "rejected" in Settings, and voice says the region isn't reporting. Replacing the key forgets
   every read and refusal made with the old one, including a read still in flight.
4. One estimate treatment for every section without usable reports (missing key, refused key,
   lapsed report): no number, "Some sections have no road reports", nothing promised.
5. A current caution elsewhere may lead the banner, but it says which region isn't reporting.
6. Station temperatures: °C as sent, unless the station names a unit; exact in both unit systems.
7. Stored trips are re-cut when the section rules or data change (``store.upgrade_sections``).
"""
from __future__ import annotations

import copy
import dataclasses
import json
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase, TestCase

from road_conditions import assistant, estimate, match, segments, settings_views, state, store, text, worker
from road_conditions.models import FeedSnapshot, ProviderCheck, Trip
from road_conditions.providers import FEEDS, REGIONS, ProviderError, ab511, key_refused
from road_conditions.providers.base import KEY_REJECTED

from . import helpers as H
from . import variants as V
from .test_closure_sources import _airdrie_trip, _pullman_trip
from .test_steps import NOW, _Steps

AB_KEY, WA_KEY = "ab511_key", "wsdot_access_code"
AB_FEEDS = sorted(k for k, f in FEEDS.items() if f.needs_key == AB_KEY)
WA_FEEDS = sorted(k for k, f in FEEDS.items() if f.needs_key == WA_KEY)
WR = "ab511.winterroads"
FIXTURES = Path(__file__).parent / "fixtures"


def _banner_html(html):
    html = re.sub(r'<template class="rc-(?:step|part)"[\s\S]*?</template>', "", html)
    return re.search(r'<section class="rc-banner[\s\S]*?</section>', html).group(0)


class _Trip(_Steps):
    """One stored trip and the recorded feeds, through the real store, page and voice."""

    make_trip = staticmethod(_airdrie_trip)
    dest = {"fwd": "to Airdrie", "rev": "to Sun Peaks"}

    def setUp(self):
        super().setUp()
        self.trip = self.make_trip()
        self.data, self.meta, _ = V.build("open")
        for r in self.data[WR]["records"]:
            r.update(reported_at=(NOW - timedelta(hours=1)).isoformat(), kind="bare_dry", condition="Bare Dry",
                     visibility="good", secondary=[])

    def matched(self, data=None):
        secs = self.trip.sections
        return match.match_trip(H.roads(secs), secs, segments.line_of(self.trip.route), data or self.data)

    def ab_reports(self, data=None):
        """``{section idx: [report ids]}`` for the Alberta sections with winter road reports."""
        m = self.matched(data)
        return {s["idx"]: [r["id"] for r in m["sections"][s["idx"]]["road_reports"]]
                for s in self.trip.sections if s["region"] == "AB" and m["sections"][s["idx"]]["road_reports"]}

    def report(self, rid, data=None):
        return next(r for r in (data or self.data)[WR]["records"] if r["id"] == rid)

    def _patched(self, data, meta, outdated, t):
        return mock.patch.multiple("road_conditions.store", now_utc=mock.Mock(return_value=t),
                                   load_feeds=mock.Mock(return_value=(copy.deepcopy(data), meta, list(outdated))),
                                   provider_key=mock.Mock(return_value="x"))

    def st(self, data=None, meta=None, direction="fwd", t=NOW, outdated=()):
        store._match_cache.clear()
        with self._patched(data or self.data, meta or self.meta, outdated, t):
            return store.trip_state(store.get_trip(self.trip.pk), direction, t)

    def page(self, data=None, meta=None, direction="fwd", t=NOW, outdated=()):
        store._match_cache.clear()
        with self._patched(data or self.data, meta or self.meta, outdated, t), \
                mock.patch("road_conditions.views._now", return_value=t):
            return self.client.get(f"/?trip={self.trip.pk}&dir={direction}").content.decode()

    def say(self, data=None, meta=None, direction="fwd", t=NOW, outdated=()):
        store._match_cache.clear()
        with self._patched(data or self.data, meta or self.meta, outdated, t):
            return assistant.summary({"trip": self.trip.name, "direction": self.dest[direction]},
                                     now=t, wait=0).answer

    def rows(self, st, region="AB"):
        return [r for r in st["rows"] if r["section"]["region"] == region]

    def row(self, st, idx):
        return next(r for r in st["rows"] if r["idx"] == idx)

    def assert_withheld(self, st, data, meta, direction, why=estimate.WHY_CHECKING, outdated=()):
        e = st["estimate"]
        self.assertFalse(e["ok"], e)
        self.assertIsNone(e["minutes"])
        self.assertEqual(e["why"], why)
        banner = _banner_html(self.page(data, meta, direction, outdated=outdated))
        self.assertIn("No estimate", banner)
        self.assertIn(why, banner)
        self.assertNotRegex(banner, r"About \d")
        said = self.say(data, meta, direction, outdated=outdated)
        self.assertIsNone(said["estimate_min"])
        return banner, said


# ── 1. no winter road evidence is never Open ──

class MissingWinterRoadEvidenceTests(_Trip):
    def assert_gap(self, st, idx, note):
        row = self.row(st, idx)
        self.assertEqual((row["state"], row["note"]), ("unknown", note), idx)
        self.assertIs(row["closure_sources"]["road_report"], False)
        self.assertFalse(row["closure_current"])

    def test_baseline_bare_reports_open_alberta(self):
        st = self.st()
        for r in self.rows(st):
            self.assertTrue(r["closure_current"], r["idx"])
            self.assertIs(r["closure_sources"]["road_report"], True)

    def test_no_winter_road_snapshot(self):
        data, meta = copy.deepcopy(self.data), copy.deepcopy(self.meta)
        data[WR] = {"records": []}
        meta[WR] = dict(meta[WR], checked_at=None)
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction)
                ab = self.rows(st)
                self.assertTrue(ab)
                for r in ab:
                    self.assert_gap(st, r["idx"], "Road reports unavailable")
                _, said = self.assert_withheld(st, data, meta, direction)
                self.assertIn(estimate.SPOKEN_CHECKING, said["say"])
                self.assertNotIn("open all the way", said["say"].lower())

    def test_winter_road_snapshot_from_an_older_corridor_revision(self):
        # The route was edited and the events read finished first: the winter road snapshot was read
        # for the old corridor, so load_feeds drops it and lists it as outdated.
        rev, bbox = store.corridor()
        for k, d in self.data.items():
            checked = self.meta[k]["checked_at"]
            if checked is None or k not in FEEDS:
                continue
            store.save_snapshot(k, d, checked, rev - 1 if k == WR else rev,
                                bbox if FEEDS[k].corridor else None)
        with mock.patch("road_conditions.store.provider_key", return_value="x"):
            data, meta, outdated = store.load_feeds()
        self.assertEqual(outdated, [WR])
        self.assertIsNone(meta[WR]["checked_at"])
        self.assertIsNotNone(meta["ab511.events"]["checked_at"])
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction, outdated=outdated)
                for r in self.rows(st):
                    self.assert_gap(st, r["idx"], "Road reports unavailable")
                self.assert_withheld(st, data, meta, direction, outdated=outdated)

    def test_no_report_next_to_a_valid_report(self):
        reps = self.ab_reports()
        idx, ids = next((i, ids) for i, ids in reps.items() if len(ids) >= 2)
        data = copy.deepcopy(self.data)
        self.report(ids[0], data).update(kind="no_report", condition="No Report")
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, None, direction)
                self.assert_gap(st, idx, "No winter road report")
                # The other Alberta stretches, with only valid reports, are still evidence.
                others = [r for r in self.rows(st) if r["idx"] != idx and r["idx"] in reps]
                self.assertTrue(others and all(r["closure_sources"]["road_report"] for r in others))
                self.assert_withheld(st, data, None, direction)


# ── 2. a current Closed / Travel Not Recommended speaks while events are down or stale ──

class CurrentWarningWithoutEventsTests(_Trip):
    def setUp(self):
        super().setUp()
        self.idx, ids = next(iter(self.ab_reports().items()))
        self.rid = ids[0]

    def events(self, how):
        meta = copy.deepcopy(self.meta)
        if how == "down":
            meta["ab511.events"] = dict(meta["ab511.events"], checked_at=None, error="HTTP 503")
        else:
            meta["ab511.events"] = dict(meta["ab511.events"],
                                        checked_at=NOW - state.EVENTS_STALE - timedelta(minutes=15))
        return meta

    def with_kind(self, kind, age=timedelta(hours=1)):
        data = copy.deepcopy(self.data)
        self.report(self.rid, data).update(kind=kind, condition=kind, reported_at=(NOW - age).isoformat())
        return data

    def test_a_current_closed_is_relayed(self):
        data = self.with_kind("closed")
        for how in ("down", "stale"):
            meta = self.events(how)
            for direction in ("fwd", "rev"):
                with self.subTest(events=how, direction=direction):
                    st = self.st(data, meta, direction)
                    self.assertEqual(self.row(st, self.idx)["state"], "closed")
                    self.assertEqual(st["state"], "closed")
                    self.assertIsNone(st["estimate"]["rows"][self.idx])
                    self.assert_withheld(st, data, meta, direction, why=estimate.WHY_CLOSED)
                    said = self.say(data, meta, direction)
                    self.assertIn("closed", said["say"].lower())
                    self.assertEqual(said["state"], "closed")

    def test_a_current_travel_not_recommended_is_relayed_and_takes_the_row_minutes(self):
        data = self.with_kind("not_recommended")
        for how in ("down", "stale", None):
            meta = self.events(how) if how else self.meta
            for direction in ("fwd", "rev"):
                with self.subTest(events=how, direction=direction):
                    st = self.st(data, meta, direction)
                    row = self.row(st, self.idx)
                    self.assertEqual(row["state"], "caution")
                    mine = [ln for ln in row["lines"] if not ln["other"]]
                    self.assertTrue(mine[0].get("not_recommended"), [ln["text"] for ln in mine])
                    self.assertIsNone(st["estimate"]["rows"][self.idx])
                    self.assertEqual(st["state"], "caution")
                    self.assertIn("travel not recommended", st["reason"].lower())
                    self.assert_withheld(st, data, meta, direction, why=estimate.WHY_NOT_RECOMMENDED)
                    said = self.say(data, meta, direction)
                    self.assertIn(estimate.SPOKEN_NOT_RECOMMENDED, said["say"])
                    self.assertIn("travel not recommended", said["say"].lower())

    def test_a_lapsed_travel_not_recommended_drives_nothing(self):
        live = state.feed_live_limit(WR)
        cases = {
            "report age": (self.with_kind("not_recommended", state.ROAD_REPORT_STALE + timedelta(hours=1)), self.meta),
            "feed liveness": (self.with_kind("not_recommended"),
                              dict(copy.deepcopy(self.meta), **{WR: dict(self.meta[WR],
                                                                        checked_at=NOW - live - timedelta(minutes=1))})),
        }
        for name, (data, meta) in cases.items():
            for direction in ("fwd", "rev"):
                with self.subTest(lapsed=name, direction=direction):
                    st = self.st(data, meta, direction)
                    row = self.row(st, self.idx)
                    self.assertNotEqual(row["state"], "caution")
                    self.assertFalse(row["closure_current"])
                    self.assertNotIn("travel not recommended", st["reason"].lower())
                    self.assertIsNotNone(st["estimate"]["rows"][self.idx])
                    self.assert_withheld(st, data, meta, direction)
                    said = self.say(data, meta, direction)
                    self.assertNotIn("travel not recommended", said["say"].lower())


# ── 3. one provider-wide refusal ──

class _Refusal:
    key = feeds = region = None

    def refused(self, feed):
        meta = copy.deepcopy(self.meta)
        meta[feed] = dict(meta[feed], error=KEY_REJECTED)        # the other feeds keep fresh snapshots
        return meta

    def test_each_keyed_feed_refusing_alone(self):
        for feed in self.feeds:
            meta = self.refused(feed)
            self.assertTrue(all(meta[k]["checked_at"] for k in self.feeds if k != feed))
            for direction in ("fwd", "rev"):
                with self.subTest(feed=feed, direction=direction):
                    st = self.st(None, meta, direction)
                    mine = self.rows(st, self.region)
                    self.assertTrue(mine)
                    for r in mine:
                        self.assertTrue(r["rejected"], r["idx"])
                        self.assertEqual((r["state"], r["note"]), ("unknown", "Road reports unavailable"))
                        self.assertFalse(r["closure_current"])
                    self.assertNotEqual(st["state"], "open")
                    self.assert_withheld(st, self.data, meta, direction)
                    said = self.say(None, meta, direction)
                    for word in ("key", "code", "511", "WSDOT", "Settings"):
                        self.assertNotIn(word, said["say"])

    def test_settings_uses_the_same_rule_and_replacement_forgets_it(self):
        fm = text.Fmt(False, ZoneInfo("America/Vancouver"))
        cfg = dict(REGIONS[self.region], region=self.region)
        rev, bbox = store.corridor()
        for feed in self.feeds:
            with self.subTest(feed=feed):
                ProviderCheck.objects.all().delete()
                FeedSnapshot.objects.all().delete()
                for k in self.feeds:
                    store.save_snapshot(k, self.data[k], NOW - timedelta(minutes=2), rev,
                                        bbox if FEEDS[k].corridor else None)
                    ProviderCheck.objects.create(key=k, checked_at=NOW, ok=k != feed,
                                                 error=KEY_REJECTED if k == feed else "")
                self.assertEqual(store.key_state(self.key, keys={self.key}), "rejected")
                checks = {c.key: c for c in ProviderCheck.objects.all()}
                self.assertTrue(key_refused(self.key, {k: c.error for k, c in checks.items()}))
                status = settings_views.source_status(self.feeds, checks, {k: NOW for k in self.feeds}, fm, NOW,
                                                      cfg, {self.key}, [])
                self.assertTrue(status["rejected"], status)
                self.assertEqual(status["cls"], "err")

                store.forget_key_reads(self.key)
                self.assertEqual(store.key_state(self.key, keys={self.key}), "ok")
                self.assertFalse(FeedSnapshot.objects.filter(key__in=self.feeds).exists())
                for c in ProviderCheck.objects.filter(key__in=self.feeds):
                    self.assertEqual((c.checked_at, c.ok, c.error, c.failures), (None, False, "", 0))
                with mock.patch("road_conditions.store.provider_key", return_value="x"):
                    _, meta, _ = store.load_feeds()
                self.assertTrue(all(meta[k]["checked_at"] is None and not meta[k]["error"] for k in self.feeds))

    def test_a_read_in_flight_when_the_key_is_replaced_is_dropped(self):
        for feed in self.feeds:
            f = FEEDS[feed]
            for outcome in ("refused", "good"):
                with self.subTest(feed=feed, outcome=outcome):
                    ProviderCheck.objects.all().delete()
                    FeedSnapshot.objects.all().delete()

                    def fetch(ctx, feed=feed, outcome=outcome):
                        store.forget_key_reads(self.key)      # replaced while this read was out
                        if outcome == "refused":
                            raise ProviderError(feed, KEY_REJECTED)
                        return {"records": []}

                    with mock.patch.dict(FEEDS, {feed: dataclasses.replace(f, fetch=fetch)}), \
                            mock.patch("road_conditions.store.provider_key", return_value="x"):
                        self.assertFalse(worker.run_feed(feed, None))
                    self.assertFalse(FeedSnapshot.objects.filter(key=feed).exists())
                    self.assertFalse(ProviderCheck.objects.filter(key=feed).exclude(error="").exists())
                    self.assertEqual(store.key_state(self.key, keys={self.key}), "ok")

    def test_a_read_with_the_current_key_is_stored(self):
        feed = self.feeds[0]
        f = FEEDS[feed]
        with mock.patch.dict(FEEDS, {feed: dataclasses.replace(f, fetch=lambda ctx: {"records": []})}), \
                mock.patch("road_conditions.store.provider_key", return_value="x"):
            self.assertTrue(worker.run_feed(feed, None))
            with mock.patch.dict(FEEDS, {feed: dataclasses.replace(
                    f, fetch=mock.Mock(side_effect=ProviderError(feed, KEY_REJECTED)))}):
                worker.run_feed(feed, None)
        self.assertEqual(store.key_state(self.key, keys={self.key}), "rejected")


class AlbertaRefusalTests(_Refusal, _Trip):
    key, feeds, region = AB_KEY, AB_FEEDS, "AB"

    def test_voice_names_the_region(self):
        said = self.say(None, self.refused(AB_FEEDS[-1]))["say"]
        self.assertIn("The Alberta part isn't reporting.", said)


class WashingtonRefusalTests(_Refusal, _Trip):
    key, feeds, region = WA_KEY, WA_FEEDS, "WA"
    make_trip = staticmethod(_pullman_trip)
    dest = {"fwd": "to Pullman", "rev": "to Mercer Island"}


# ── 4. one estimate treatment for every section without usable reports ──

class EstimateTreatmentTests(_Trip):
    def causes(self):
        missing = copy.deepcopy(self.meta)
        refused = copy.deepcopy(self.meta)
        for k in AB_FEEDS:
            missing[k] = dict(missing[k], configured=False, checked_at=None)
        refused[AB_FEEDS[0]] = dict(refused[AB_FEEDS[0]], error=KEY_REJECTED)
        lapsed = copy.deepcopy(self.data)
        for r in lapsed[WR]["records"]:
            r["reported_at"] = (NOW - state.ROAD_REPORT_STALE - timedelta(hours=1)).isoformat()
        return {"missing key": (self.data, missing), "refused key": (self.data, refused),
                "lapsed report": (lapsed, self.meta)}

    def test_every_cause_gets_the_same_treatment(self):
        for cause, (data, meta) in self.causes().items():
            for direction in ("fwd", "rev"):
                with self.subTest(cause=cause, direction=direction):
                    st = self.st(data, meta, direction)
                    banner, said = self.assert_withheld(st, data, meta, direction)
                    self.assertEqual(estimate.WHY_CHECKING, "Some sections have no road reports")
                    self.assertNotIn("Shown again", banner)
                    self.assertNotIn(state.CLOSURE_NOTE, banner)
                    self.assertIn(estimate.SPOKEN_CHECKING, said["say"])


# ── 5. a caution elsewhere may lead, but says which region isn't reporting ──

class CautionLeadsWhileAlbertaIsSilentTests(_Trip):
    TAIL_DOWN = "Alberta road reports aren’t available right now."
    TAIL_NO_KEY = "No road data for the Alberta part of this trip: it isn’t set up on this hub."

    def check(self, data, meta, tail, spoken, states):
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction)
                self.assertEqual(st["state"], "caution", st["reason"])
                self.assertTrue(st["reason"].endswith(tail), st["reason"])
                self.assertEqual(st["reason"].count(tail), 1)
                self.assertTrue(all(r["state"] in states for r in self.rows(st)))
                self.assertTrue(any(r["state"] == "caution" for r in self.rows(st, "BC")))
                self.assert_withheld(st, data, meta, direction)
                said = self.say(data, meta, direction)["say"]
                self.assertIn(spoken, said)

    def test_refused(self):
        meta = copy.deepcopy(self.meta)
        meta["ab511.cameras"] = dict(meta["ab511.cameras"], error=KEY_REJECTED)
        self.check(self.data, meta, self.TAIL_DOWN, "The Alberta part isn't reporting.", ("unknown",))

    def test_stale(self):
        meta = copy.deepcopy(self.meta)
        meta["ab511.events"] = dict(meta["ab511.events"], checked_at=NOW - state.EVENTS_STALE - timedelta(minutes=5))
        self.check(self.data, meta, self.TAIL_DOWN, "The Alberta part isn't reporting.", ("stale", "unknown"))

    def test_no_key(self):
        meta = copy.deepcopy(self.meta)
        for k in AB_FEEDS:
            meta[k] = dict(meta[k], configured=False, checked_at=None)
        self.check(self.data, meta, self.TAIL_NO_KEY, "There's no road data for the Alberta part.", ("nodata",))

    def test_a_lapsed_travel_not_recommended_never_drives_the_banner(self):
        data = copy.deepcopy(self.data)
        for r in data[WR]["records"]:
            r.update(kind="not_recommended", condition="Travel Not Recommended",
                     reported_at=(NOW - state.ROAD_REPORT_STALE - timedelta(minutes=1)).isoformat())
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, None, direction)
                self.assertEqual(st["state"], "caution")
                self.assertNotIn("travel not recommended", st["reason"].lower())
                self.assertTrue(all(r["state"] == "unknown" for r in self.rows(st) if r["idx"] in self.ab_reports(data)))
                self.assert_withheld(st, data, None, direction)


# ── 6. station temperatures ──

class StationUnitTests(SimpleTestCase):
    METRIC = text.Fmt(False, ZoneInfo("America/Edmonton"))
    IMPERIAL = text.Fmt(True, ZoneInfo("America/Edmonton"))

    def station(self, sid):
        body = H.load("ab511_stations.json")
        return next(r for r in ab511.parse_stations(body, None)["records"] if r["id"] == f"ab511:{sid}")

    def test_recorded_values_are_celsius_as_sent(self):
        st = self.station(3261)                       # recorded '-13.4' and '-12.21'
        self.assertEqual((st["air_c"], st["road_c"]), (-13.4, -12.21))
        self.assertEqual((self.METRIC.temp(st["air_c"]), self.METRIC.temp(st["road_c"])), ("−13°C", "−12°C"))
        self.assertEqual((self.IMPERIAL.temp(st["air_c"]), self.IMPERIAL.temp(st["road_c"])), ("8°F", "10°F"))
        st = self.station(3266)                       # '-3.9' and '-7.81'
        self.assertEqual((self.METRIC.temp(st["air_c"]), self.METRIC.temp(st["road_c"])), ("−4°C", "−8°C"))
        self.assertEqual((self.IMPERIAL.temp(st["air_c"]), self.IMPERIAL.temp(st["road_c"])), ("25°F", "18°F"))

    def test_an_explicit_unit_is_honoured(self):
        base = {"Id": 1, "Latitude": 51.1, "Longitude": -115.4, "LastUpdated": 1798302750}
        cases = [({"TemperatureUnit": "°F", "AirTemperature": "14", "PavementTemperature": "-4"}, (-10.0, -20.0)),
                 ({"Units": "Fahrenheit", "AirTemperature": "41", "PavementTemperature": "32"}, (5.0, 0.0)),
                 ({"TemperatureUnit": "C", "AirTemperature": "-8.5", "PavementTemperature": "-11"}, (-8.5, -11.0)),
                 ({"AirTemperature": "-8.5", "PavementTemperature": None}, (-8.5, None))]
        for extra, want in cases:
            with self.subTest(extra=extra):
                (st,) = ab511.parse_stations([dict(base, **extra)], None)["records"]
                self.assertEqual((st["air_c"], st["road_c"]), want)
        (st,) = ab511.parse_stations([dict(base, TemperatureUnit="F", AirTemperature="10")], None)["records"]
        self.assertAlmostEqual(st["air_c"], -12.222222, places=5)    # not rounded at parse time
        self.assertEqual((self.METRIC.temp(st["air_c"]), self.IMPERIAL.temp(st["air_c"])), ("−12°C", "10°F"))


# ── 7. stored trips are re-cut for the current regions ──

class UpgradeSectionsTests(TestCase):
    def setUp(self):
        self.trip = _airdrie_trip()
        self.old = json.loads((FIXTURES / "airdrie_sections_0_2_0b7.json").read_text("utf-8"))
        Trip.objects.filter(pk=self.trip.pk).update(sections=self.old, sections_key="")
        self.rev = Trip.objects.get(pk=self.trip.pk).revision

    def test_commit_trip_records_the_key(self):
        t = _pullman_trip()
        self.assertEqual(t.sections_key, segments.sections_key())

    def test_recut_once_then_idempotent(self):
        self.assertEqual(store.upgrade_sections(), [self.trip.pk])
        t = Trip.objects.get(pk=self.trip.pk)
        self.assertEqual(t.revision, self.rev + 1)
        self.assertEqual(t.sections_key, segments.sections_key())
        self.assertIn("AB", {s["region"] for s in t.sections})
        self.assertEqual(store.upgrade_sections(), [])
        self.assertEqual(Trip.objects.get(pk=self.trip.pk).revision, self.rev + 1)

    def test_unchanged_sections_only_record_the_key(self):
        secs = segments.build_sections(self.trip.route, "Sun Peaks", "Airdrie")
        Trip.objects.filter(pk=self.trip.pk).update(sections=secs, sections_key="old")
        self.assertEqual(store.upgrade_sections(), [])
        t = Trip.objects.get(pk=self.trip.pk)
        self.assertEqual((t.revision, t.sections_key), (self.rev, segments.sections_key()))

    def test_an_edit_during_the_recut_wins(self):
        real = segments.build_sections

        def edited_meanwhile(*a, **kw):
            Trip.objects.filter(pk=self.trip.pk).update(revision=self.rev + 5, sections=[{"edited": True}])
            return real(*a, **kw)

        with mock.patch("road_conditions.segments.build_sections", side_effect=edited_meanwhile):
            self.assertEqual(store.upgrade_sections(), [])
        t = Trip.objects.get(pk=self.trip.pk)
        self.assertEqual((t.revision, t.sections, t.sections_key), (self.rev + 5, [{"edited": True}], ""))

    def test_a_trip_that_cant_be_cut_keeps_its_sections(self):
        for effect in (ValueError("crossing gone"), lambda *a, **kw: []):
            with self.subTest(effect=effect), \
                    mock.patch("road_conditions.segments.build_sections", side_effect=effect), \
                    self.assertLogs("road_conditions", "WARNING"):
                self.assertEqual(store.upgrade_sections(), [])
            t = Trip.objects.get(pk=self.trip.pk)
            self.assertEqual((t.sections, t.sections_key, t.revision), (self.old, "", self.rev))
        self.assertEqual(store.upgrade_sections(), [self.trip.pk])      # and is tried again next start

    def test_the_key_changes_with_the_section_data(self):
        k = segments.sections_key()
        segments.sections_key.cache_clear()
        try:
            with mock.patch.object(segments, "SECTION_RULES", segments.SECTION_RULES + 1):
                self.assertNotEqual(segments.sections_key(), k)
        finally:
            segments.sections_key.cache_clear()
        self.assertEqual(segments.sections_key(), k)


class _Stop(BaseException):
    pass


class WorkerStartTests(SimpleTestCase):
    def run_loop(self, upgrade):
        wake = SimpleNamespace(clear=mock.Mock(side_effect=_Stop), wait=mock.Mock(), set=mock.Mock())
        with mock.patch.object(worker, "wait_for_schema"), mock.patch.object(worker, "close_old_connections"), \
                mock.patch.object(worker, "_wake", wake), \
                mock.patch("road_conditions.store.upgrade_sections", upgrade), self.assertRaises(_Stop):
            worker._loop()
        return wake

    def test_the_worker_recuts_trips_before_polling(self):
        upgrade = mock.Mock(return_value=[])
        wake = self.run_loop(upgrade)
        upgrade.assert_called_once_with()
        wake.clear.assert_called_once()           # then the poll loop starts

    def test_a_failed_recut_never_stops_polling(self):
        with self.assertLogs("road_conditions", "ERROR"):
            wake = self.run_loop(mock.Mock(side_effect=RuntimeError("db")))
        wake.clear.assert_called_once()
