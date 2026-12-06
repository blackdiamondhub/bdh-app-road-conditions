"""Spoken summaries: the UX voice rules on the recorded data and variants."""
import re
import unittest
from datetime import timedelta
from zoneinfo import ZoneInfo

from road_conditions import match, state, text, voice

from . import helpers as H
from . import variants as V

BC = text.Fmt(False, ZoneInfo("America/Vancouver"))
WA = text.Fmt(True, ZoneInfo("America/Los_Angeles"))
NOW = H.CAPTURED


def say(name, trip_fn=H.sumas, direction="fwd", fmt=BC, mutate=None):
    data, meta, _ = V.build(name)
    if mutate:
        mutate(data, meta)
    trip, secs, line = trip_fn()
    m = match.match_trip(H.roads(secs), secs, line, data)
    st = state.evaluate(trip, secs, m, meta, direction, NOW, fmt, H.borders(data) if trip["crossing"] else None)
    return voice.spoken(trip, st, fmt, NOW)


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
                                   "and wet. The border wait into the US is 10 minutes.")
        self.assertEqual(a["state"], "open")

    def test_caution(self):
        a = say("caution")
        self.check_rules(a)
        self.assertEqual(a["say"], "Roads are open with caution at the Coquihalla summit. The Coquihalla summit is "
                                   "minus three degrees and snowy. The border wait into the US is 10 minutes.")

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
                                   "light rain and snow. The rest of the way to Pullman is open.")

    def test_stale_border(self):
        a = say("stale_border")
        self.check_rules(a)
        self.assertTrue(a["say"].endswith("The border wait into the US isn't updating."), a["say"])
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
            s["reported_at"] = (NOW - timedelta(hours=2)).isoformat()

        a = say("open", mutate=stale)
        self.check_rules(a)
        self.assertEqual(a["state"], "unknown")

    def test_no_wsdot(self):
        a = say("no_wsdot", H.pullman, "fwd", WA)
        self.check_rules(a)
        self.assertEqual(a["say"], "I don't have road reports for the way to Pullman.")

    def test_caution_never_calls_an_unreporting_section_open(self):
        def mutate(data, meta):
            # Chains on the pass (fresh), but every other weather station is two hours old.
            for s in data["wsdot.weather"]["records"]:
                s["reported_at"] = (NOW - timedelta(hours=2)).isoformat()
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
                with self.subTest(name=name, direction=d):
                    self.check_rules(say(name, trip_fn, d, fmt))
