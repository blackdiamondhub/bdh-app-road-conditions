"""Settings → Road Conditions: admin checks, CSRF, previews and saves, removal and the WSDOT code."""
from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import requests
from django.test import RequestFactory, TestCase

from road_conditions import routing, settings_views, store
from road_conditions.models import ProviderCheck, RouteDraft, Trip
from road_conditions.providers import ProviderError
from road_conditions.providers.base import KEY_REJECTED

from . import helpers as H

SENTINEL = "SENTINEL-c0de-9f2e"
SUN_PEAKS = SimpleNamespace(latitude=50.88, longitude=-119.89, has_coordinates=True, timezone="America/Vancouver")
MERCER = {"label": "Mercer Island", "lat": 47.5707, "lon": -122.2221}
PULLMAN = {"label": "Pullman", "lat": 46.7313, "lon": -117.1796}
MUTATIONS = ("/settings/preview", "/settings/save", "/settings/rebuild", "/settings/delete", "/settings/wsdot",
             "/settings/key/ab511", "/settings/key/wsdot")


class FakeResp:
    def __init__(self, status, body=b""):
        self.status_code, self.body, self.headers = status, body, {}

    def iter_content(self, n):
        yield self.body

    def close(self):
        pass


class FakeSession:
    """Answers every GET with ``answer`` (a FakeResp or an exception) and remembers the URLs."""

    def __init__(self, answer):
        self.answer, self.headers, self.urls = answer, {}, []

    def get(self, url, **kw):
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _guest():
    return SimpleNamespace(is_authenticated=True, is_active=True, is_staff=False)


class _Base(TestCase):
    client_class = H.AppClient

    def setUp(self):
        store._match_cache.clear()
        store.forget_secret_cache()
        routing.reset()
        for p in (mock.patch("bdh_sdk.location.location", return_value=SUN_PEAKS),
                  mock.patch("bdh_sdk.location.tzinfo", return_value=ZoneInfo("America/Vancouver")),
                  mock.patch("bdh_sdk.units.system", return_value="metric"),
                  mock.patch("road_conditions.store.now_utc", return_value=H.CAPTURED),
                  mock.patch("road_conditions.worker.refresh_now"),
                  mock.patch("bdh_sdk.secrets.get", side_effect=lambda *a, **k: self.vault.get(a[0], "")),
                  mock.patch("bdh_sdk.secrets.set", side_effect=self._vault_set)):
            p.start()
            self.addCleanup(p.stop)
        self.vault = {}
        self.sumas = Trip.objects.get()          # the seeded trip

    def _vault_set(self, name, value, **kw):
        self.vault[name] = value

    def admin(self):
        p = mock.patch("road_conditions.settings_views.is_admin", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def post(self, url, body, client=None):
        return (client or self.client).post(url, json.dumps(body), content_type="application/json")

    def route_to_pullman(self):
        return mock.patch("road_conditions.routing.route", return_value=H.load("osrm_pullman.json"))

    def add_pullman(self):
        with self.route_to_pullman():
            token = self.post("/settings/preview", {"origin": MERCER, "dest": PULLMAN, "crossing": ""}).json()["token"]
        resp = self.post("/settings/save", {"name": "Mercer Island – Pullman", "token": token, "shown_first": False})
        self.assertEqual(resp.status_code, 200, resp.content)
        return Trip.objects.get(pk=resp.json()["id"])


class AccessTests(_Base):
    URLS = ("/settings/", "/settings/search?q=Pullman") + MUTATIONS

    def test_anonymous_gets_403_everywhere(self):
        for url in self.URLS:
            with self.subTest(url):
                resp = self.client.get(url) if url.startswith(("/settings/?", "/settings/search")) or url == "/settings/" \
                    else self.post(url, {})
                self.assertEqual(resp.status_code, 403)

    def test_guest_gets_403_everywhere(self):
        rf = RequestFactory()
        views = {"/settings/": settings_views.settings_page, "/settings/search": settings_views.search,
                 "/settings/preview": settings_views.preview, "/settings/save": settings_views.save,
                 "/settings/rebuild": settings_views.rebuild,
                 "/settings/delete": settings_views.delete, "/settings/wsdot": settings_views.wsdot_code}
        for url, view in views.items():
            with self.subTest(url):
                req = rf.get(url) if url in ("/settings/", "/settings/search") else \
                    rf.post(url, "{}", content_type="application/json")
                req.user = _guest()
                self.assertEqual(view(req).status_code, 403)
        for source in ("ab511", "wsdot"):
            with self.subTest(source):
                req = rf.post(f"/settings/key/{source}", "{}", content_type="application/json")
                req.user = _guest()
                self.assertEqual(settings_views.provider_key(req, source).status_code, 403)

    def test_real_admin_identity_passes(self):
        req = RequestFactory().get("/settings/")
        req.user = SimpleNamespace(is_authenticated=True, is_active=True, is_staff=True)
        self.assertTrue(settings_views.is_admin(req))
        req.user = _guest()
        self.assertFalse(settings_views.is_admin(req))
        req.user = SimpleNamespace(is_authenticated=True, is_active=False, is_staff=True)
        self.assertFalse(settings_views.is_admin(req))

    def test_mutations_refuse_get(self):
        self.admin()
        for url in MUTATIONS:
            with self.subTest(url):
                self.assertEqual(self.client.get(url).status_code, 405)

    def test_missing_csrf_is_refused(self):
        self.admin()
        strict = H.AppClient(enforce_csrf_checks=True)
        body = {"trip_id": self.sumas.pk, "revision": self.sumas.revision, "name": "Changed"}
        for url in MUTATIONS:
            with self.subTest(url):
                self.assertEqual(self.post(url, body, strict).status_code, 403)
        self.assertEqual(Trip.objects.get().name, self.sumas.name)
        # With the page's token it goes through.
        page = strict.get("/settings/")
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()).group(1)
        resp = strict.post("/settings/save", json.dumps(body), content_type="application/json",
                           HTTP_X_CSRFTOKEN=token)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Trip.objects.get().name, "Changed")


class PageTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin()

    def html(self, url="/settings/"):
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def test_extends_the_sdk_settings_shell(self):
        html = self.html()
        # The SDK's settings shell (the hub's own when the tests run inside the hub).
        self.assertIn('class="hst', html)
        self.assertIn("<h2>Road Conditions</h2>", html)
        self.assertIn("road_conditions/settings.css", html)

    def test_trip_list_and_sources(self):
        html = self.html()
        self.assertIn(self.sumas.name, html)
        self.assertIn("Shown first", html)
        self.assertIn("Border: Sumas / Abbotsford-Huntingdon", html)
        # No trip goes into Washington or Alberta yet: a muted line, and a key form per keyed provider.
        self.assertIn("No access code yet. No trip goes into Washington.", html)
        self.assertIn("No key yet. No trip goes into Alberta.", html)
        self.assertIn('data-url="' + H.app_url("settings/key/ab511") + '"', html)
        self.assertIn('data-url="' + H.app_url("settings/key/wsdot") + '"', html)
        self.assertIn('aria-label="511 Alberta developer key"', html)
        self.assertIn('placeholder="Developer key"', html)
        order = [html.index(s) for s in ("DriveBC · British Columbia", "511 Alberta</b>", "WSDOT · Washington",
                                          "Border waits")]
        self.assertEqual(order, sorted(order))
        self.assertIn("Place search by Photon, routes by OSRM.", html)

    def test_saved_code_is_never_shown(self):
        self.vault[store.WSDOT_SECRET] = SENTINEL
        html = self.html()
        self.assertNotIn(SENTINEL, html)
        self.assertIn('value="••••••••"', html)
        self.assertIn("Replace", html)
        self.assertIn("Code saved · not read yet", html)
        self.assertNotIn("No access code yet", html)

    def test_no_road_data_pill_for_a_washington_trip_without_code(self):
        self.add_pullman()
        html = self.html()
        self.assertIn("No road data", html)

    def test_remove_is_a_compact_danger_hold(self):
        pullman = self.add_pullman()
        html = self.html(f"/settings/?trip={pullman.pk}")
        btn = re.search(r'<button[^>]*id="rcs-remove"[^>]*>(.*?)</button>', html, re.S)
        self.assertIsNotNone(btn)
        tag = btn.group(0)
        for attr in ("data-bdh-hold", 'data-hold-variant="compact"', 'data-hold-tone="danger"', 'type="button"'):
            self.assertIn(attr, tag)
        label = re.sub(r"<[^>]+>", "", btn.group(1)).strip()
        self.assertEqual(label, "Remove Mercer Island – Pullman")
        self.assertFalse(label.lower().startswith("hold"))
        self.assertNotIn("disabled", tag.split(">")[0])

    def test_only_trip_cannot_be_removed(self):
        html = self.html(f"/settings/?trip={self.sumas.pk}")
        tag = re.search(r'<button[^>]*id="rcs-remove"[^>]*>', html).group(0)
        self.assertIn("disabled", tag)
        self.assertIn("The only trip can't be removed", html)

    def test_edit_shows_stored_sections_without_routing(self):
        with mock.patch("road_conditions.routing.route") as route:
            html = self.html(f"/settings/?trip={self.sumas.pk}")
        route.assert_not_called()
        self.assertIn("Edit trip", html)
        self.assertEqual(html.count('class="rcs-sec"'), len(self.sumas.sections))
        self.assertIn("DriveBC", html)
        self.assertIn('id="rcs-save" disabled', html)

    def test_new_trip_form(self):
        html = self.html("/settings/?trip=new")
        self.assertIn("New trip", html)
        self.assertIn(">Add trip</button>", html)
        self.assertNotIn('id="rcs-remove"', html)
        self.assertNotIn("+ Add trip", html)


class SearchTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin()

    def test_results_from_photon(self):
        session = FakeSession(FakeResp(200, json.dumps(H.load("photon.json")).encode()))
        with mock.patch("road_conditions.routing.Http", return_value=__import__(
                "road_conditions.providers", fromlist=["Http"]).Http(session=session)):
            resp = self.client.get("/settings/search?q=Pullman")
        self.assertEqual(resp.status_code, 200)
        places = resp.json()["places"]
        self.assertTrue(places)
        self.assertTrue({"label", "detail", "lat", "lon"} <= set(places[0]))
        self.assertIn("q=Pullman", session.urls[0])

    def test_short_queries_make_no_call(self):
        with mock.patch("road_conditions.routing._get") as get:
            self.assertEqual(self.client.get("/settings/search?q=Pu").json(), {"places": []})
        get.assert_not_called()

    def test_budget_says_busy(self):
        with mock.patch("road_conditions.routing._take", side_effect=routing.Busy("photon")):
            resp = self.client.get("/settings/search?q=Pullman")
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["error"], "Place search busy. Try again in a minute.")


class PreviewSaveTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin()

    def preview(self, **body):
        body.setdefault("origin", MERCER)
        body.setdefault("dest", PULLMAN)
        body.setdefault("crossing", "")
        with self.route_to_pullman():
            return self.post("/settings/preview", body)

    def test_preview_builds_a_draft_and_changes_nothing(self):
        rev = store.corridor()[0]
        resp = self.preview()
        self.assertEqual(resp.status_code, 200)
        j = resp.json()
        self.assertTrue(j["token"])
        self.assertTrue(j["sections"])
        self.assertTrue(all(s["provider"] == "No data" for s in j["sections"] if s["no_data"]))
        self.assertIn("WSDOT access code", j["note"])
        self.assertIn("I-90", j["summary"])
        self.assertEqual(Trip.objects.count(), 1)
        self.assertEqual(store.corridor()[0], rev)
        self.assertEqual(RouteDraft.objects.count(), 1)

    def test_preview_with_code_names_wsdot(self):
        self.vault[store.WSDOT_SECRET] = SENTINEL
        j = self.preview().json()
        self.assertIn("WSDOT", {s["provider"] for s in j["sections"]})
        self.assertIsNone(j["note"])

    def test_mid_route_crossing_is_refused(self):
        # Beta: a crossing must be a trip end. One part-way along (or merely near the route) could
        # announce the wrong wait, so it's refused before any routing call.
        kamloops = {"label": "Kamloops", "lat": 50.6745, "lon": -120.3273}
        seattle = {"label": "Seattle", "lat": 47.6062, "lon": -122.3321}
        for origin, dest in ((MERCER, PULLMAN), (kamloops, seattle), (seattle, kamloops)):
            with mock.patch("road_conditions.routing.route") as route:
                resp = self.post("/settings/preview", {"origin": origin, "dest": dest, "crossing": "sumas"})
            self.assertEqual(resp.status_code, 400)
            self.assertIn("has to be the start or end of the trip", resp.json()["error"])
            route.assert_not_called()
        self.assertEqual(RouteDraft.objects.count(), 0)

    def test_crossing_at_an_end_is_accepted(self):
        kamloops = {"label": "Kamloops", "lat": 50.6745, "lon": -120.3273}
        border = {"label": "Sumas border", "lat": 49.0020, "lon": -122.2650}
        with mock.patch("road_conditions.routing.route", return_value=H.load("osrm_sumas_via11.json")):
            resp = self.post("/settings/preview", {"origin": kamloops, "dest": border, "crossing": "sumas"})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(RouteDraft.objects.count(), 1)

    def test_unknown_crossing_and_same_place(self):
        self.assertEqual(self.preview(crossing="nowhere").status_code, 400)
        self.assertEqual(self.preview(dest=MERCER).status_code, 400)
        self.assertEqual(self.preview(dest={"label": "x"}).status_code, 400)

    def test_route_failure_keeps_the_trip(self):
        before = Trip.objects.get()
        with mock.patch("road_conditions.routing.route", side_effect=ProviderError("routing.osrm", "HTTP 400")):
            resp = self.post("/settings/preview", {"trip_id": before.pk, "revision": before.revision,
                                                   "origin": MERCER, "dest": PULLMAN, "crossing": ""})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"],
                         "Couldn't find a route from Mercer Island to Pullman. The trip still uses its last route.")
        after = Trip.objects.get()
        self.assertEqual((after.revision, after.route), (before.revision, before.route))

    def test_route_service_busy(self):
        with mock.patch("road_conditions.routing._take", side_effect=routing.Busy("osrm")):
            resp = self.post("/settings/preview", {"origin": MERCER, "dest": PULLMAN})
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["error"], "Route service busy. Try again in a minute.")

    def test_save_a_new_trip_from_the_draft(self):
        rev = store.corridor()[0]
        t = self.add_pullman()
        self.assertEqual((t.origin_label, t.dest_label, t.route_source), ("Mercer Island", "Pullman", "osrm"))
        self.assertFalse(t.shown_first)
        self.assertEqual(t.position, 1)
        self.assertGreater(store.corridor()[0], rev)
        self.assertEqual(RouteDraft.objects.count(), 0)
        self.assertTrue(Trip.objects.get(pk=self.sumas.pk).shown_first)

    def test_shown_first_moves(self):
        t = self.add_pullman()
        resp = self.post("/settings/save", {"trip_id": t.pk, "revision": t.revision, "name": t.name,
                                            "shown_first": True})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Trip.objects.get(pk=t.pk).shown_first)
        self.assertFalse(Trip.objects.get(pk=self.sumas.pk).shown_first)

    def test_name_only_edit_makes_no_route_call(self):
        with mock.patch("road_conditions.routing.route") as route:
            resp = self.post("/settings/save", {"trip_id": self.sumas.pk, "revision": self.sumas.revision,
                                                "name": "  Sun Peaks   to Sumas ", "shown_first": True})
        route.assert_not_called()
        self.assertEqual(resp.status_code, 200)
        t = Trip.objects.get()
        self.assertEqual(t.name, "Sun Peaks to Sumas")
        self.assertEqual(t.sections, self.sumas.sections)

    def test_bad_names(self):
        base = {"trip_id": self.sumas.pk, "revision": self.sumas.revision}
        self.assertEqual(self.post("/settings/save", dict(base, name=" ")).status_code, 400)
        self.assertEqual(self.post("/settings/save", dict(base, name="x" * 61)).status_code, 400)
        self.assertEqual(self.post("/settings/save", dict(base, name="x" * 60)).status_code, 200)

    def test_two_admins_first_save_wins(self):
        t = self.sumas
        tokens = []
        for _ in range(2):
            tokens.append(self.preview(trip_id=t.pk, revision=t.revision).json()["token"])
        first = self.post("/settings/save", {"trip_id": t.pk, "revision": t.revision, "name": "First",
                                             "token": tokens[0], "shown_first": True})
        self.assertEqual(first.status_code, 200)
        stored = Trip.objects.get()
        second = self.post("/settings/save", {"trip_id": t.pk, "revision": t.revision, "name": "Second",
                                              "token": tokens[1], "shown_first": True})
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.json()["error"], settings_views.STALE_MSG)
        after = Trip.objects.get()
        self.assertEqual((after.name, after.revision, after.route), (stored.name, stored.revision, stored.route))
        self.assertEqual(after.name, "First")

    def test_stale_preview_is_refused(self):
        resp = self.preview(trip_id=self.sumas.pk, revision=self.sumas.revision - 1 or 99)
        self.assertEqual(resp.status_code, 409)

    def test_draft_for_another_trip_is_refused(self):
        token = self.preview().json()["token"]           # a new-trip draft
        resp = self.post("/settings/save", {"trip_id": self.sumas.pk, "revision": self.sumas.revision,
                                            "name": "x", "token": token})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(Trip.objects.get().name, self.sumas.name)

    def test_expired_draft(self):
        token = self.preview().json()["token"]
        RouteDraft.objects.update(created_at=H.CAPTURED - timedelta(hours=1))
        resp = self.post("/settings/save", {"name": "x", "token": token})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Trip.objects.count(), 1)

    def test_new_trip_needs_a_route(self):
        self.assertEqual(self.post("/settings/save", {"name": "x"}).status_code, 400)


class DeleteTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin()

    def test_last_trip_stays(self):
        resp = self.post("/settings/delete", {"trip_id": self.sumas.pk, "revision": self.sumas.revision})
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(Trip.objects.filter(pk=self.sumas.pk).exists())

    def test_remove_and_stale_remove(self):
        t = self.add_pullman()
        stale = self.post("/settings/delete", {"trip_id": t.pk, "revision": t.revision - 1})
        self.assertEqual(stale.status_code, 409)
        ok = self.post("/settings/delete", {"trip_id": t.pk, "revision": t.revision})
        self.assertEqual(ok.status_code, 200)
        self.assertFalse(Trip.objects.filter(pk=t.pk).exists())


class WsdotCodeTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin()

    def save_code(self, answer, code=SENTINEL):
        from road_conditions.providers import Http

        session = FakeSession(answer)
        with mock.patch("road_conditions.settings_views.Http", return_value=Http(session=session)), \
                self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("road_conditions").debug("start")
            resp = self.post("/settings/wsdot", {"code": code})
        return resp, session, "\n".join(logs.output)

    def test_accepted_code_is_stored(self):
        resp, session, logs = self.save_code(FakeResp(200, json.dumps(H.load("wsdot_passes.json")).encode()))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        self.assertEqual(self.vault[store.WSDOT_SECRET], SENTINEL)
        self.assertFalse(ProviderCheck.objects.filter(key="wsdot.code").exists())
        self.assertIn("GetMountainPassConditionsAsJson", session.urls[0])
        self.assertNotIn(SENTINEL, resp.content.decode())
        self.assertNotIn(SENTINEL, logs)
        self.assertEqual(store.wsdot_code(), SENTINEL)   # the cache was dropped

    def test_failures_keep_the_old_code_and_leak_nothing(self):
        self.vault[store.WSDOT_SECRET] = "old-code"
        REFUSED = "Not saved: WSDOT didn't accept this code. The saved code is still in use."
        NO_ANSWER = "Not saved: WSDOT didn't answer. Try again in a minute. The saved code is still in use."
        cases = {
            "refused": (FakeResp(401, b"Unauthenticated"), 400, REFUSED),
            "forbidden": (FakeResp(403, b"Forbidden"), 400, REFUSED),
            "bare 400": (FakeResp(400, b"Bad Request"), 502, NO_ANSWER),
            "empty list": (FakeResp(200, b"[]"), 400, REFUSED),
            "bad json": (FakeResp(200, b"<html>" + SENTINEL.encode()), 400, REFUSED),
            "server error": (FakeResp(503, SENTINEL.encode()), 502, NO_ANSWER),
            "timeout": (requests.Timeout(f"https://wsdot.wa.gov/?AccessCode={SENTINEL}"), 502, NO_ANSWER),
            "connection": (requests.ConnectionError(f"AccessCode={SENTINEL}"), 502, NO_ANSWER),
        }
        for name, (answer, status, message) in cases.items():
            with self.subTest(name):
                resp, _, logs = self.save_code(answer)
                self.assertEqual(resp.status_code, status)
                self.assertEqual(resp.json()["error"], message)
                self.assertEqual(self.vault[store.WSDOT_SECRET], "old-code")
                self.assertNotIn(SENTINEL, resp.content.decode())
                self.assertNotIn(SENTINEL, logs)
        self.assertFalse(ProviderCheck.objects.filter(key="wsdot.code").exists())

    def test_vault_failure_says_so_without_the_code(self):
        from road_conditions.providers import Http

        session = FakeSession(FakeResp(200, json.dumps(H.load("wsdot_passes.json")).encode()))
        with mock.patch("road_conditions.settings_views.Http", return_value=Http(session=session)), \
                mock.patch("bdh_sdk.secrets.set", side_effect=RuntimeError(SENTINEL)), \
                self.assertLogs("road_conditions", level=logging.DEBUG) as logs:
            resp = self.post("/settings/wsdot", {"code": SENTINEL})
        self.assertEqual(resp.status_code, 502)
        self.assertNotIn(SENTINEL, resp.content.decode())
        self.assertNotIn(SENTINEL, "\n".join(logs.output))

    def test_blank_or_spaced_codes_make_no_call(self):
        for code in ("", "   ", "two words"):
            with self.subTest(code=code):
                resp, session, _ = self.save_code(FakeResp(200, b"[1]"), code=code)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(session.urls, [])


AB_SECRET = "ab511_key"


class AbKeyTests(_Base):
    """The 511 Alberta key: checked against the smallest feed, stored only when accepted, never echoed."""

    def setUp(self):
        super().setUp()
        self.admin()
        self.assertGreaterEqual(len(SENTINEL), 8)     # passes KEY_SHAPE: the provider decides

    def save_key(self, answer, key=SENTINEL, source="ab511"):
        from road_conditions.providers import Http

        session = FakeSession(answer)
        with mock.patch("road_conditions.settings_views.Http", return_value=Http(session=session)), \
                self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("road_conditions").debug("start")
            resp = self.post(f"/settings/key/{source}", {"key": key})
        return resp, session, "\n".join(logs.output)

    def test_accepted_key_is_stored_and_its_feeds_start_afresh(self):
        from road_conditions.models import FeedSnapshot

        ProviderCheck.objects.create(key="ab511.events", checked_at=H.CAPTURED, ok=False, error=KEY_REJECTED,
                                     failures=3)
        ProviderCheck.objects.create(key="ab511.cameras", checked_at=H.CAPTURED, ok=True, error="", failures=0)
        # Last good reads made with the old key: they must not speak for the new one.
        for k in ("ab511.winterroads", "ab511.cameras", "drivebc.events"):
            store.save_snapshot(k, {"records": [{"id": k}]}, H.CAPTURED, store.corridor()[0], None)
        stations = H.raw("ab511_stations.json")
        with mock.patch("road_conditions.worker.refresh_now") as refresh:
            resp, session, logs = self.save_key(FakeResp(200, stations))
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json(), {"ok": True})
        self.assertEqual(self.vault[AB_SECRET], SENTINEL)
        self.assertIn("weatherstations", session.urls[0])
        for k in ("ab511.events", "ab511.cameras"):
            check = ProviderCheck.objects.get(key=k)
            self.assertIsNone(check.checked_at)
            self.assertEqual((check.ok, check.failures, check.error), (False, 0, ""))
        self.assertEqual(sorted(FeedSnapshot.objects.values_list("key", flat=True)), ["drivebc.events"])
        self.assertEqual(store.key_state("ab511_key"), "ok")
        refresh.assert_called_once()
        self.assertTrue(all(k.startswith("ab511.") for k in refresh.call_args[0][0]))
        self.assertNotIn(SENTINEL, resp.content.decode())
        self.assertNotIn(SENTINEL, logs)

    def test_failures_say_what_happened_to_the_saved_key(self):
        refused = "Not saved: 511 Alberta didn't accept this key. "
        no_answer = "Not saved: 511 Alberta didn't answer. Try again in a minute. "
        wait = "Not saved: 511 Alberta asked the hub to wait. Try again in a minute. "
        cases = {
            "invalid key": (FakeResp(400, b'"Invalid Key"'), 400, refused),
            "forbidden": (FakeResp(403, b""), 400, refused),
            "empty list": (FakeResp(200, b"[]"), 400, refused),
            "html": (FakeResp(200, b"<html>" + SENTINEL.encode()), 400, refused),
            "rate limited": (FakeResp(429, b"Too Many Requests"), 502, wait),
            "server error": (FakeResp(500, SENTINEL.encode()), 502, no_answer),
            "timeout": (requests.Timeout(f"https://511.alberta.ca/api/v2/get/weatherstations?key={SENTINEL}"), 502,
                        no_answer),
            "connection": (requests.ConnectionError(f"key={SENTINEL}"), 502, no_answer),
        }
        for saved, kept in (("", "No key is saved yet."), ("old-key-123", "The saved key is still in use.")):
            for name, (answer, status, message) in cases.items():
                with self.subTest(name, saved=bool(saved)):
                    self.vault.clear()
                    if saved:
                        self.vault[AB_SECRET] = saved
                    store.forget_secret_cache()
                    resp, _, logs = self.save_key(answer)
                    self.assertEqual(resp.status_code, status)
                    self.assertEqual(resp.json()["error"], message + kept)
                    self.assertEqual(self.vault.get(AB_SECRET, ""), saved)
                    self.assertNotIn(SENTINEL, resp.content.decode())
                    self.assertNotIn(SENTINEL, logs)

    def test_a_key_of_the_wrong_shape_makes_no_call(self):
        for key in ("", "   ", "two words", "short", "x" * 101, "ключ-ключ-ключ"):
            with self.subTest(key=key):
                resp, session, _ = self.save_key(FakeResp(200, b"[1]"), key=key)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.json()["tone"], "neutral")
                self.assertEqual(resp.json()["error"], "Not saved: that doesn't look like a key. "
                                 "Paste the developer key from 511.alberta.ca.")
                self.assertEqual(session.urls, [])

    def test_unknown_source_is_404(self):
        resp, session, _ = self.save_key(FakeResp(200, b"[1]"), source="drivebc")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(session.urls, [])


class SourceStatusTests(TestCase):
    """Each status line of a Data sources row, from the one helper every row uses (UX 7)."""

    FEEDS = ["ab511.events", "ab511.winterroads", "ab511.cameras", "ab511.stations"]

    def setUp(self):
        from road_conditions.providers import REGIONS
        from road_conditions.text import Fmt

        self.cfg = dict(REGIONS["AB"], region="AB")
        self.fm = Fmt(False, ZoneInfo("America/Vancouver"))
        self.now = H.CAPTURED

    def at(self, when):
        """"9:25 AM" for minutes ago (or a datetime): the wording the rows use for times."""
        dt = when if not isinstance(when, int) else self.now - timedelta(minutes=when)
        return settings_views._when(self.fm, dt, self.now)

    def status(self, checks=(), snaps=None, keys=("ab511_key",), trips=(), feeds=None):
        return settings_views.source_status(feeds or self.FEEDS, {c.key: c for c in checks}, snaps or {}, self.fm,
                                            self.now, self.cfg, set(keys), trips)

    def check(self, key, minutes=0, ok=True, error=""):
        return SimpleNamespace(key=key, checked_at=self.now - timedelta(minutes=minutes), ok=ok, error=error)

    def trip(self, name, regions):
        return SimpleNamespace(name=name, sections=[{"region": r} for r in regions])

    def test_no_key_with_a_trip_into_alberta(self):
        st = self.status(keys=(), trips=[self.trip("Airdrie", ["BC", "AB"]), self.trip("Sumas", ["BC", "WA"])])
        self.assertEqual((st["cls"], st["icon"]), ("amb", "⚠"))
        self.assertEqual(st["text"], "No key yet. Airdrie's Alberta sections show “No data for this section”.")
        st = self.status(keys=(), trips=[self.trip("Airdrie", ["BC", "AB"]), self.trip("Banff", ["BC", "AB"])])
        self.assertEqual(st["text"], "No key yet. 2 trips' Alberta sections show “No data for this section”.")

    def test_no_key_and_no_trip_into_alberta(self):
        st = self.status(keys=(), trips=[self.trip("Sumas", ["BC", "WA"])])
        self.assertEqual((st["cls"], st["icon"], st["text"]), ("dim", "", "No key yet. No trip goes into Alberta."))

    def test_saved_not_read_yet(self):
        st = self.status(checks=[SimpleNamespace(key="ab511.events", checked_at=None, ok=False, error="")])
        self.assertEqual((st["cls"], st["icon"], st["text"]), ("info", "ⓘ", "Key saved · not read yet"))

    def test_working(self):
        st = self.status(checks=[self.check(k, 5) for k in self.FEEDS], snaps={"ab511.events": self.now})
        self.assertEqual((st["cls"], st["icon"], st["text"]), ("okc", "✓", f"Working · last read {self.at(0)}"))

    def test_turned_down_while_polling(self):
        old = self.now - timedelta(days=2, hours=1)
        st = self.status(checks=[self.check("ab511.events", ok=False, error=KEY_REJECTED)],
                         snaps={"ab511.events": old})
        self.assertEqual((st["cls"], st["icon"], st["rejected"]), ("err", "✕", True))
        self.assertEqual(st["text"], f"511 Alberta doesn't accept the saved key · last read {self.at(old)}")
        self.assertEqual(st["text2"], "Alberta sections show “Unknown” until it's replaced.")
        st = self.status(checks=[self.check("ab511.events", ok=False, error=KEY_REJECTED)])
        self.assertEqual(st["text"], "511 Alberta doesn't accept the saved key · never read")

    def test_not_answering(self):
        st = self.status(checks=[self.check("ab511.events", 1), self.check("ab511.winterroads", 0, False, "HTTP 503")],
                         snaps={"ab511.events": self.now - timedelta(minutes=30)})
        self.assertEqual((st["cls"], st["icon"]), ("amb", "⚠"))
        self.assertEqual(st["text"], f"Not answering: 511 Alberta winter roads · tried {self.at(0)} · last read {self.at(30)}")

    def test_rate_limited(self):
        st = self.status(checks=[self.check("ab511.events", 0, False, "HTTP 429")],
                         snaps={"ab511.events": self.now - timedelta(minutes=5)})
        self.assertEqual((st["cls"], st["icon"], st["text"]),
                         ("info", "ⓘ", f"511 Alberta asked the hub to wait · last read {self.at(5)}"))

    def test_wsdot_uses_the_same_pattern(self):
        from road_conditions.providers import REGIONS

        self.cfg = dict(REGIONS["WA"], region="WA")
        st = self.status(keys=(), trips=[self.trip("Pullman", ["BC", "WA"])])
        self.assertEqual(st["text"], "No access code yet. Pullman's Washington sections show “No data for this section”.")
        st = self.status(checks=[self.check("wsdot.alerts", ok=False, error=KEY_REJECTED)], keys=("wsdot_access_code",),
                         feeds=["wsdot.alerts", "wsdot.cameras", "wsdot.weather", "wsdot.passes"])
        self.assertTrue(st["text"].startswith("WSDOT doesn't accept the saved code · "))

    def test_keyless_rows_say_last_read(self):
        st = settings_views.source_status(["drivebc.events"], {"drivebc.events": self.check("drivebc.events")},
                                          {"drivebc.events": self.now}, self.fm, self.now)
        self.assertEqual(st["text"], f"Working · last read {self.at(0)}")


class RoutingBudgetTests(TestCase):
    def setUp(self):
        routing.reset()
        self.now = [1000.0]
        p = mock.patch("road_conditions.routing._clock", side_effect=lambda: self.now[0])
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(routing.reset)

    def test_one_per_second_and_sixty_per_ten_minutes(self):
        routing._take("photon")
        with self.assertRaises(routing.Busy):
            routing._take("photon")
        for _ in range(59):
            self.now[0] += 1.0
            routing._take("photon")
        self.now[0] += 1.0
        with self.assertRaises(routing.Busy):
            routing._take("photon")      # 60 in the last 10 minutes
        self.now[0] += 600
        routing._take("photon")

    def test_twenty_routes_an_hour(self):
        for _ in range(20):
            routing._take("osrm")
            self.now[0] += 1.0
        with self.assertRaises(routing.Busy):
            routing._take("osrm")
        self.now[0] += 3600
        routing._take("osrm")

    def test_429_backs_off_a_minute_and_answers_are_cached(self):
        from road_conditions.providers import Http

        busy = Http(session=FakeSession(FakeResp(429)))
        with self.assertRaises(routing.Busy):
            routing.search("Pullman", http=busy)
        self.now[0] += 30
        with self.assertRaises(routing.Busy):
            routing._take("photon")
        self.now[0] += 31
        ok = FakeSession(FakeResp(200, json.dumps(H.load("photon.json")).encode()))
        first = routing.search("Pullman", http=Http(session=ok))
        self.now[0] += 5
        again = routing.search("Pullman", http=Http(session=ok))
        self.assertEqual(first, again)
        self.assertEqual(len(ok.urls), 1)
        self.assertNotIn("Mercer", ok.urls[0])
