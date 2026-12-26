"""Spoken summaries: the UX voice rules on the recorded data and variants."""
import re
import unittest
from datetime import timedelta
from zoneinfo import ZoneInfo

from road_conditions import estimate, match, state, text, voice

from . import helpers as H
from . import variants as V
from .test_drive_times import pullman_route, sumas_route

BC = text.Fmt(False, ZoneInfo("America/Vancouver"))
WA = text.Fmt(True, ZoneInfo("America/Los_Angeles"))
NOW = H.CAPTURED


def say(name, trip_fn=H.sumas, direction="fwd", fmt=BC, mutate=None, timed=True, now=NOW):
    data, meta, _ = V.build(name)
    if mutate:
        mutate(data, meta)
    trip, secs, line = trip_fn()
    m = match.match_trip(H.roads(secs), secs, line, data)
    st = state.evaluate(trip, secs, m, meta, direction, NOW, fmt, H.borders(data) if trip["crossing"] else None)
    if timed:  # as store.trip_state does, from the trip's recorded route
        route, rsecs = (sumas_route if trip_fn is H.sumas else pullman_route)()
        st["estimate"] = estimate.for_trip({"id": 1, "revision": 1, "route_key": name, "typical_drive_s": None},
                                           route, rsecs, st, NOW)
    return voice.spoken(trip, st, fmt, now)


class VoiceRuleMixin:
    def check_rules(self, answer):
        s = answer["say"]
        sentences = [x for x in re.split(r"(?<=[.!?])\s+", s) if x]
        self.assertLessEqual(len(sentences), 3, s)
        self.assertLessEqual(len(s.split()), 40, s)
        self.assertNotRegex(s, r"\bkm\b|\bmi\b|[Ee]xit \d|°|\u2212|UTC|PST|PDT|MST", s)
        self.assertNotIn("Other direction", s)


class VoiceTests(VoiceRuleMixin, unittest.TestCase):
    def test_clear(self):
        a = say("open")
        self.check_rules(a)
        self.assertEqual(a["say"], "Roads are open all the way to the US border. The Coquihalla summit is one degree "
                                   "and wet. About three hours and forty minutes, including ten minutes at the border, "
                                   "plus possible delays that aren't timed.")
        self.assertEqual(say("open", timed=False)["say"],
                         "Roads are open all the way to the US border. The Coquihalla summit is one degree "
                         "and wet. The border wait into the US is 10 minutes.")
        self.assertEqual(a["state"], "open")

    def test_caution(self):
        a = say("caution")
        self.check_rules(a)
        self.assertEqual(a["say"], "Roads are open with caution at the Coquihalla summit. The Coquihalla summit is "
                                   "minus three degrees and snowy. About three hours and forty minutes, including ten "
                                   "minutes at the border, plus possible delays that aren't timed.")

    def test_closed(self):
        a = say("closed")
        self.check_rules(a)
        self.assertTrue(a["say"].startswith("The Coquihalla is closed both ways near the summit after a vehicle "
                                            "incident; the next update is at 3 PM."), a["say"])
        self.assertNotIn("Highway 3", a["say"])  # never invent a detour

    def test_pullman_imperial(self):
        a = say("pass_chains", H.pullman, "fwd", WA)
        self.check_rules(a)
        self.assertEqual(a["say"], "Snoqualmie Pass eastbound needs traction tires; it's thirty-three degrees with "
                                   "light rain and snow. The rest of the way to Pullman is open. About four hours and "
                                   "forty minutes of driving, plus possible delays that aren't timed.")

    def test_stale_border(self):
        a = say("stale_border")
        self.check_rules(a)
        self.assertIn("The border wait into the US isn't updating.", a["say"])
        self.assertTrue(a["say"].endswith("not counting the border wait or possible delays."), a["say"])
        self.assertNotRegex(a["say"], r"\d+ minute")

    def test_border_updated_at_after_30_minutes(self):
        def older(data, meta):
            r = next(x for x in data["border.cbp"]["records"] if x["crossing"] == "sumas")
            r["reported_at"] = (NOW - timedelta(minutes=40)).isoformat()

        a = say("open", mutate=older)
        self.assertTrue(a["say"].endswith("is 10 minutes, updated at 1 PM."), a["say"])

    def test_stale_source(self):
        a = say("unknown")
        self.check_rules(a)
        self.assertEqual(a["state"], "unknown")
        self.assertNotIn("open", a["say"].lower().replace("aren't updating", ""))

    def test_stale_pass(self):
        def stale(data, meta):
            s = next(x for x in data["drivebc.stations"]["records"] if x["name"] == "Coquihalla Summit")
            s["reported_at"] = (NOW - state.DRIVEBC_STATION_STALE - timedelta(minutes=1)).isoformat()

        a = say("open", mutate=stale)
        self.check_rules(a)
        self.assertEqual(a["state"], "unknown")

    def test_no_wsdot(self):
        a = say("no_wsdot", H.pullman, "fwd", WA)
        self.check_rules(a)
        # No key: no road reports for any section, so no drive time either (lead ruling: one treatment
        # for missing, refused and lapsed road data).
        self.assertEqual(a["say"], "I don't have road reports for the way to Pullman. "
                                   + estimate.SPOKEN_CHECKING)

    def test_caution_never_calls_an_unreporting_section_open(self):
        def mutate(data, meta):
            # Chains on the pass (fresh), but every other weather station is two hours old.
            for s in data["wsdot.weather"]["records"]:
                s["reported_at"] = (NOW - state.WSDOT_STATION_STALE - timedelta(minutes=1)).isoformat()
        for name in ("pass_chains",):
            a = say(name, H.pullman, "fwd", WA, mutate)
            self.check_rules(a)
            self.assertEqual(a["state"], "caution")
            self.assertNotIn("is open", a["say"])
            self.assertIn("isn't reporting", a["say"])

    def test_stale_closure_is_not_spoken_as_current(self):
        def mutate(data, meta):
            meta["drivebc.events"]["checked_at"] = NOW - timedelta(minutes=45)
        a = say("closed", mutate=mutate)
        self.assertEqual(a["state"], "unknown")
        self.assertNotIn("is closed", a["say"])

    def test_every_variant_and_direction_keeps_the_rules(self):
        for name in V.VARIANTS:
            trip_fn, fmt = (H.pullman, WA) if name in ("no_wsdot", "pass_chains") else (H.sumas, BC)
            for d in ("fwd", "rev"):
                for timed in (True, False):
                    with self.subTest(name=name, direction=d, timed=timed):
                        a = say(name, trip_fn, d, fmt, timed=timed)
                        self.check_rules(a)
                        self.assertNotIn("charg", a["say"].lower())
                        if not timed:
                            self.assertIsNone(a["estimate_min"])
                            self.assertNotIn("About", a["say"])


class VoiceEstimateTests(VoiceRuleMixin, unittest.TestCase):
    """The estimate is the last sentence, says what it leaves out, and matches ``estimate_min``."""

    def test_open_with_the_border_wait(self):
        a = say("open")
        self.check_rules(a)
        self.assertTrue(a["say"].endswith(" About three hours and forty minutes, including ten minutes at the border, "
                                          "plus possible delays that aren't timed."), a["say"])
        self.assertNotIn("The border wait into", a["say"])   # folded into the estimate
        self.assertEqual(a["estimate_min"], 220)   # 3 h 30 calibrated driving + 10 min wait

    def test_closed_has_no_drive_time(self):
        a = say("closed")
        self.check_rules(a)
        self.assertIsNone(a["estimate_min"])
        self.assertNotRegex(a["say"], r"About|hours? and")
        if "drive time" in a["say"]:
            self.assertTrue(a["say"].endswith(estimate.SPOKEN_CLOSED), a["say"])

    def test_unknown_border_wait_is_said_to_be_left_out(self):
        a = say("stale_border")
        self.check_rules(a)
        self.assertEqual(a["estimate_min"], 210)
        self.assertIn("About three hours and thirty minutes of driving, not counting the border wait", a["say"])

    def test_caution_delays_are_said_to_be_untimed(self):
        a = say("caution")
        self.check_rules(a)
        self.assertIn("possible delays", a["say"])
        self.assertEqual(a["estimate_min"], 220)

    def test_a_lapsed_border_wait_drops_out_of_the_spoken_time(self):
        later = NOW + timedelta(minutes=61)   # past the border wait's 60 min limit, nothing refreshed
        a = say("open", now=later)
        self.assertEqual(a["estimate_min"], 210)
        self.assertNotIn("at the border.", a["say"])

    def test_untimed_trip_says_nothing_about_time(self):
        a = say("open", timed=False)
        self.assertIsNone(a["estimate_min"])
        self.assertNotIn("About", a["say"])
        self.assertNotIn("drive time", a["say"])

    def test_checking_says_no_estimate(self):
        st = {"state": "checking", "word": "Checking", "direction": "fwd", "rows": [], "border": None,
              "estimate": {"ok": True, "minutes": 210, "parts": [{"kind": "drive", "min": 210}], "notes": [],
                           "withhold_at": None}}
        a = voice.spoken({"origin": "Sun Peaks", "dest": "the US border"}, st, BC, NOW)
        self.assertIsNone(a["estimate_min"])
        self.assertNotIn("About", a["say"])

    def test_speech_and_page_agree(self):
        """The spoken minutes are the page's banner minutes for the same state and time."""
        from road_conditions import present

        for name in ("open", "stale_border", "caution"):
            with self.subTest(name=name):
                data, meta, _ = V.build(name)
                trip, secs, line = H.sumas()
                m = match.match_trip(H.roads(secs), secs, line, data)
                st = state.evaluate(trip, secs, m, meta, "fwd", NOW, BC, H.borders(data))
                route, rsecs = sumas_route()
                st["estimate"] = estimate.for_trip({"id": 1, "revision": 1, "route_key": name, "typical_drive_s": None},
                                                   route, rsecs, st, NOW)
                page = present.estimate_view(st, NOW)
                spoken = voice.spoken(trip, st, BC, NOW)
                self.assertEqual(page["headline"], estimate.headline(estimate.live(st["estimate"], NOW)))
                self.assertIn(text.duration_spoken(spoken["estimate_min"]), spoken["say"])
