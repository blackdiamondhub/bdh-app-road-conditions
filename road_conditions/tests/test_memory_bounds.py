"""The memory bounds of the 96 MB budget: one feed parse at a time, a cap on page renders
at once, and one shared copy of each feed and trip match. Each was measured (tracemalloc: four big
feeds parsed together +13.7 MB against +7.8 MB one at a time; 16 renders together +33 MB; the gate
OOM-killed with stale match versions kept). The tests catch the class of bug: anything that
lets the poller's parses, the page renders or the caches add up without limit."""
from __future__ import annotations

import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from road_conditions import store, views, worker
from road_conditions.providers import base
from road_conditions.providers.base import Http

from . import helpers as H
from .test_views import _Base, _load

BODIES = {
    "GetAlertsAsJson": "wsdot_alerts.json",
    "GetMountainPassConditionsAsJson": "wsdot_passes.json",
    "GetCamerasAsJson": "wsdot_cameras.json",
    "GetCurrentWeatherInformationAsJson": "wsdot_weather.json",
    "/api/webcams/": "drivebc_webcams.json",
    "/weather/current/": "drivebc_weather_current.json",
    "/weather/hef/": "drivebc_weather_hef.json",
    "bwtnew": "cbp_bwtnew.json",
}
FEEDS = ["drivebc.webcams", "drivebc.stations", "drivebc.hef", "border.cbp",
         "wsdot.alerts", "wsdot.passes", "wsdot.cameras", "wsdot.weather"]


class _Resp:
    def __init__(self, body):
        self.status_code, self.body, self.headers = 200, body, {}

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            time.sleep(0.002)  # a slow-ish download, so downloads overlap
            yield self.body[i:i + n]

    def close(self):
        pass


class _Session:
    headers: dict = {}

    def get(self, url, **kw):
        name = next(v for k, v in BODIES.items() if k in url)
        return _Resp(H.raw(name))


class _Peak:
    """Counts callers inside at once."""

    def __init__(self):
        self.now = self.max = 0
        self.lock = threading.Lock()

    def wrap(self, fn, hold=0.03, check=None):
        def inner(*a, **kw):
            with self.lock:
                self.now += 1
                self.max = max(self.max, self.now)
            try:
                if check:
                    check()
                time.sleep(hold)
                return fn(*a, **kw)
            finally:
                with self.lock:
                    self.now -= 1
        return inner


class FeedParseGateTests(SimpleTestCase):
    def _run_all(self, parses, stores):
        http = Http(session=_Session())
        errors = []

        def gate_held():
            if not base.parse_gate_busy():
                errors.append("stored without the parse gate")

        real_save = mock.Mock(return_value=True)
        with mock.patch.object(base, "parse_json", parses.wrap(base.parse_json)), \
                mock.patch.object(worker.store, "save_snapshot", stores.wrap(real_save, 0.01, gate_held)), \
                mock.patch.object(worker.store, "corridor", return_value=(1, None)), \
                mock.patch.object(worker.store, "provider_key", return_value="x"), \
                mock.patch.object(worker.store, "last_read", return_value=None), \
                mock.patch.object(worker, "ProviderCheck"):
            results = {}
            ts = [threading.Thread(target=lambda k=k: results.__setitem__(k, worker.run_feed(k, http))) for k in FEEDS]
            [t.start() for t in ts]
            [t.join(timeout=60) for t in ts]
            self.assertFalse(any(t.is_alive() for t in ts), "a feed read hung (gate deadlock)")
        return results, errors

    def test_feed_reads_never_parse_at_once(self):
        parses, stores = _Peak(), _Peak()
        results, errors = self._run_all(parses, stores)
        self.assertEqual(results, {k: True for k in FEEDS})
        self.assertEqual(parses.max, 1, "two feeds were parsed at once")
        self.assertEqual(stores.max, 1)
        self.assertEqual(errors, [])
        self.assertFalse(base.parse_gate_busy(), "a finished read let go of the gate")

    def test_a_failed_read_lets_go_of_the_gate(self):
        http = Http(session=_Session())
        pc = mock.Mock()
        pc.objects.get_or_create.return_value = (mock.Mock(failures=0), True)
        with mock.patch.object(worker.store, "corridor", return_value=(1, None)), \
                mock.patch.object(worker.store, "provider_key", return_value="x"), \
                mock.patch.object(worker.store, "last_read", return_value=None), \
                mock.patch.object(worker, "ProviderCheck", pc), \
                mock.patch.object(base, "parse_json", side_effect=ValueError("boom")):
            self.assertFalse(worker.run_feed("border.cbp", http))
        self.assertFalse(base.parse_gate_busy())

    def test_outside_a_feed_read_there_is_no_gate(self):
        # feedcheck and the settings page use Http directly: they must never take (and keep) the gate.
        Http(session=_Session()).get("border.cbp", "https://bwt.cbp.gov/api/bwtnew")
        self.assertFalse(base.parse_gate_busy())


class RenderGateTests(_Base):
    def test_page_renders_at_once_are_capped(self):
        peak = _Peak()
        statuses, errors = [], []
        real = views.present.page

        def hit(url):
            try:
                statuses.append(self.client.get(url).status_code)
            except Exception as exc:  # noqa: BLE001
                errors.append(type(exc).__name__)

        with _load("open"), mock.patch.object(views.present, "page", peak.wrap(real, 0.05)):
            ts = [threading.Thread(target=hit, args=("/body/" if i % 2 else "/",)) for i in range(16)]
            [t.start() for t in ts]
            [t.join(timeout=120) for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(statuses, [200] * 16)
        self.assertLessEqual(peak.max, views.RENDERS)
        self.assertGreater(peak.max, 1, "renders still run side by side up to the cap")


class SharedCacheTests(SimpleTestCase):
    """The page, the camera proxy and the voice summary share one copy of each feed and of each
    trip's match. Measured in the 96 MB gate: overlapping camera requests during polling kept up to
    17 match versions and unpacked the same feed once per waiting request, and the app was OOM-killed.
    """

    def setUp(self):
        store._match_cache.clear()
        store._snap_cache.clear()
        self.addCleanup(store._match_cache.clear)
        self.addCleanup(store._snap_cache.clear)

    @staticmethod
    def _meta(i):
        return {"drivebc.events": {"checked_at": H.CAPTURED + timedelta(seconds=i)}}

    def test_old_match_versions_are_let_go(self):
        trips = [SimpleNamespace(pk=p, revision=1, sections=[]) for p in (1, 2)]
        with mock.patch.object(store.match, "match_trip", side_effect=lambda *a: object()), \
                mock.patch.object(store, "line_of", return_value=None):
            for i in range(40):
                for t in trips:
                    store.matched(t, {}, self._meta(i))
        self.assertEqual(len(store._match_cache), len(trips), "a match version outlived a newer one")

    def test_requests_arriving_together_match_once(self):
        peak, results = _Peak(), []
        trip = SimpleNamespace(pk=1, revision=1, sections=[])
        with mock.patch.object(store.match, "match_trip", peak.wrap(lambda *a: object(), 0.05)) as mt, \
                mock.patch.object(store, "line_of", return_value=None):
            ts = [threading.Thread(target=lambda: results.append(store.matched(trip, {}, self._meta(0))))
                  for _ in range(8)]
            [t.start() for t in ts]
            [t.join(timeout=30) for t in ts]
        self.assertEqual(peak.max, 1)
        self.assertEqual(len({id(r) for r in results}), 1, "the same version was matched more than once")
        self.assertEqual(len(results), 8)

    def test_requests_arriving_together_unpack_a_feed_once(self):
        blob = store._pack({"records": ["A"]})
        calls = []

        def values_list(*fields):
            row = (H.CAPTURED, 1, blob) if "payload" in fields else (H.CAPTURED, 1, 1)   # parser 1
            return mock.Mock(first=mock.Mock(return_value=row))

        fs = mock.Mock()
        fs.objects.filter.return_value.values_list.side_effect = values_list
        real = store._unpack

        def slow_unpack(b):
            calls.append(1)
            time.sleep(0.05)
            return real(b)

        results = []
        with mock.patch.object(store, "FeedSnapshot", fs), mock.patch.object(store, "_unpack", slow_unpack):
            ts = [threading.Thread(target=lambda: results.append(store._snapshot("drivebc.events")))
                  for _ in range(8)]
            [t.start() for t in ts]
            [t.join(timeout=30) for t in ts]
        self.assertEqual(len(calls), 1, "each waiting request unpacked its own copy of the feed")
        self.assertEqual(len(results), 8)
        self.assertEqual({id(r[2]) for r in results}.__len__(), 1)

class SentImageReleaseTests(_Base):
    """The class: a finished request's response outliving it with its body. Django's ASGI handler
    keeps the response in a reference cycle until the cyclic GC runs, so a camera still must let go
    of its bytes once it has been sent, whoever still holds the response object."""

    def _serve(self, path):
        import asyncio

        from django.core.handlers.asgi import ASGIHandler

        kept, sent = [], []
        real_close = views.SentResponse.close

        def close(resp):
            kept.append(resp)  # stands in for the reference cycle
            real_close(resp)

        async def go():
            asked = []

            async def receive():
                if not asked:
                    asked.append(1)
                    return {"type": "http.request", "body": b"", "more_body": False}
                await asyncio.sleep(3600)  # client still connected

            async def send(msg):
                sent.append(msg)

            scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
                     "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": "",
                     "query_string": b"", "headers": [(b"host", b"testserver")],
                     "server": ("testserver", 80), "client": ("127.0.0.1", 50000)}
            await ASGIHandler()(scope, receive, send)

        body = b"\xff\xd8" + b"x" * (1 << 20)
        with mock.patch("road_conditions.store.camera", return_value={"id": "drivebc:1"}), \
                mock.patch("road_conditions.camproxy.image", return_value=(body, "image/jpeg", None)), \
                mock.patch.object(views.SentResponse, "close", close):
            asyncio.run(go())
        return kept, sent

    def test_a_sent_still_keeps_no_body(self):
        kept, sent = self._serve(H.app_url("/cam/drivebc:1"))
        start = next(m for m in sent if m["type"] == "http.response.start")
        self.assertEqual(start["status"], 200)
        got = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        self.assertEqual(len(got), (1 << 20) + 2)  # the client got every byte
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].content, b"")  # and the leftover response holds none of them

    def test_a_sent_page_keeps_no_body(self):
        for path in ("/", "/body/"):
            with self.subTest(path=path):
                kept, sent = self._serve(H.app_url(path))
                start = next(m for m in sent if m["type"] == "http.response.start")
                self.assertEqual(start["status"], 200)
                self.assertTrue(b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"))
                self.assertEqual(len(kept), 1)
                self.assertEqual(kept[0].content, b"")

    def test_the_test_client_still_reads_the_body(self):
        with mock.patch("road_conditions.store.camera", return_value={"id": "drivebc:1"}), \
                mock.patch("road_conditions.camproxy.image", return_value=(b"jpeg", "image/jpeg", None)):
            self.assertEqual(self.client.get("/cam/drivebc:1").content, b"jpeg")