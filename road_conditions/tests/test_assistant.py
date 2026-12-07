"""The ``trip_summary`` assistant tool: trip and direction resolution, the answer and the page it shows."""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

from bdh_sdk.tools import ToolError, ToolResult
from django.test import TestCase

from road_conditions import assistant, store, text
from road_conditions.models import Trip

from .helpers import CAPTURED

SUN_PEAKS = SimpleNamespace(latitude=50.88, longitude=-119.89, has_coordinates=True, timezone="America/Vancouver")
MERCER = SimpleNamespace(latitude=47.57, longitude=-122.22, has_coordinates=True, timezone="America/Los_Angeles")


def pullman():
    f = store.seed_fields()
    f.update(name="Mercer Island ↔ Pullman", origin_label="Mercer Island", origin_lat=47.57, origin_lon=-122.22,
             dest_label="Pullman", dest_lat=46.73, dest_lon=-117.18, crossing="", shown_first=False, position=1)
    return store.commit_trip(None, None, f)


class ResolveTests(TestCase):
    def setUp(self):
        self.sumas = store.trips()[0]
        self.pullman = pullman()
        self.trips = store.trips()

    def test_trip_by_words(self):
        cases = {None: self.sumas, "": self.sumas, "the border": self.sumas, "Sun Peaks": self.sumas,
                 "Sumas": self.sumas, "Pullman": self.pullman, "to Pullman WA": self.pullman,
                 "mercer island": self.pullman}
        for said, want in cases.items():
            with self.subTest(said=said):
                self.assertEqual(assistant.find_trip(self.trips, said).pk, want.pk)
        self.assertIsNone(assistant.find_trip(self.trips, "Whistler"))

    def test_direction_words(self):
        t = self.sumas
        cases = [("to the border", "fwd"), ("to Sun Peaks", "rev"), ("from Sun Peaks", "fwd"),
                 ("to the US", "fwd"), ("southbound", "fwd"), ("northbound", "rev"), ("going home", "rev"),
                 ("", "fwd"), (None, "fwd")]
        for said, want in cases:
            with self.subTest(said=said):
                self.assertEqual(assistant.find_direction(t, said, where=SUN_PEAKS), want)

    def test_default_direction_follows_the_hub(self):
        self.assertEqual(assistant.find_direction(self.sumas, None, where=SUN_PEAKS), "fwd")
        self.assertEqual(assistant.find_direction(self.sumas, None, where=MERCER), "rev")
        self.assertEqual(assistant.find_direction(self.sumas, "home", where=MERCER), "fwd")
        self.assertEqual(assistant.find_direction(self.pullman, None, where=MERCER), "fwd")
        self.assertEqual(assistant.find_direction(self.pullman, "home", where=MERCER), "rev")
        self.assertEqual(assistant.find_direction(self.pullman, "eastbound", where=MERCER), "fwd")
        self.assertEqual(assistant.find_direction(self.pullman, "to Mercer Island", where=MERCER), "rev")


@mock.patch("bdh_sdk.location.location", return_value=SUN_PEAKS)
class ToolTests(TestCase):
    def test_tool_offered_only_with_trips(self, _loc):
        tools = assistant.tools()
        self.assertEqual([t.id for t in tools], ["trip_summary"])
        self.assertTrue(tools[0].readonly)
        Trip.objects.all().delete()  # no trips (the app never deletes the last one itself)
        self.assertEqual(assistant.tools(), [])

    def test_summary_shows_the_page(self, _loc):
        from .test_views import _load

        t = store.trips()[0]
        with mock.patch("road_conditions.worker.wait_for", return_value=False) as wait, \
                mock.patch("road_conditions.worker.starting", return_value=False), _load("open"):
            res = assistant.summary({"direction": "to Sun Peaks"}, now=CAPTURED, wait=0)
        wait.assert_not_called()
        self.assertIsInstance(res, ToolResult)
        self.assertEqual(res.show, f"/?trip={t.pk}&dir=rev&view=compact")
        self.assertIsInstance(res.answer["say"], str)
        self.assertTrue(res.answer["say"])
        # The seeded trip is timed, so the answer carries the estimate the page shows.
        self.assertIsInstance(res.answer["estimate_min"], int)
        self.assertIn(text.duration_spoken(res.answer["estimate_min"]), res.answer["say"])

    def test_no_drive_time_while_road_reports_are_unread(self, _loc):
        # No road report read yet: a closure could be there unseen, so no number is spoken.
        from road_conditions import estimate

        with mock.patch("road_conditions.worker.wait_for", return_value=False), \
                mock.patch("road_conditions.worker.starting", return_value=False):
            res = assistant.summary({"direction": "to Sun Peaks"}, now=CAPTURED, wait=0)
        self.assertIsNone(res.answer["estimate_min"])
        self.assertIn(estimate.SPOKEN_CHECKING, res.answer["say"])

    def test_waits_for_a_fresh_read_when_old(self, _loc):
        with mock.patch("road_conditions.worker.wait_for", return_value=True) as wait:
            assistant.summary({}, now=CAPTURED, wait=8)
        keys = wait.call_args[0][0]
        self.assertIn("drivebc.events", keys)
        self.assertIn("border.cbp", keys)
        self.assertNotIn("wsdot.alerts", keys)
        self.assertEqual(wait.call_args[0][1], 8)

    def test_unknown_trip_lists_the_trips(self, _loc):
        with self.assertRaises(ToolError) as cm:
            assistant.run_tool("trip_summary", {"trip": "Whistler"})
        self.assertIn("Sun Peaks", str(cm.exception))

    def test_no_trips(self, _loc):
        Trip.objects.all().delete()  # no trips (the app never deletes the last one itself)
        with self.assertRaises(ToolError):
            assistant.run_tool("trip_summary", {})

    def test_unknown_tool(self, _loc):
        with self.assertRaises(ToolError):
            assistant.run_tool("nope", {})
