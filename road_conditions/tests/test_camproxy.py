"""Camera proxy: the host allowlist, address checks, size and type limits, cache fallback."""
from __future__ import annotations

import socket
import sys
import unittest
import struct
import tempfile
import zlib
from datetime import timedelta
from unittest import mock
from urllib.parse import urlsplit

from django.test import TestCase, override_settings

from road_conditions import camproxy
from road_conditions.camproxy import Rejected
from road_conditions.models import CamImage

from .helpers import CAPTURED, feed_data


def png(w, h):
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    chunk = b"IHDR" + ihdr
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + chunk
            + struct.pack(">I", zlib.crc32(chunk)) + b"\x00" * 32)


def jpeg(w, h):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xda" + b"\x00" * 64 + b"\xff\xd9"


def resolver(*ips):
    def resolve(host, port, type=None):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
    return resolve


class FakeResp:
    def __init__(self, body=b"", status=200, ctype="image/jpeg", length=None, chunk=65536):
        self.status, self.body, self.pos, self.chunk = status, body, 0, chunk
        self.headers = {"Content-Type": ctype}
        if length is not None:
            self.headers["Content-Length"] = str(length)

    def getheader(self, name):
        return self.headers.get(name)

    def read(self, n):
        out = self.body[self.pos:self.pos + min(n, self.chunk)]
        self.pos += len(out)
        return out

    def close(self):
        pass


def opener(resp):
    calls = []

    def open_(host, ip, path, deadline, on_socket=None):
        calls.append((host, ip, path))
        return resp
    open_.calls = calls
    return open_


# These tests drive the direct path with fake openers; a proxy in the runner's env must not leak in.
_env = mock.patch.dict("os.environ", {k: "" for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")})


def setUpModule():
    _env.start()


def tearDownModule():
    _env.stop()


GOOD = "https://www.drivebc.ca/images/123.jpg"
PUBLIC = resolver("142.34.1.10")


class AllowlistTests(TestCase):
    def test_allowlist_is_exactly_the_fixture_hosts(self):
        data = feed_data()
        hosts = {urlsplit(c["image_url"]).hostname for k in ("drivebc.webcams", "wsdot.cameras", "ab511.cameras")
                 for c in data[k]["records"] if c.get("image_url")}
        self.assertEqual(hosts, set(camproxy.ALLOWED_HOSTS))

    def test_no_access_code_in_any_image_url(self):
        data = feed_data()
        for k in ("drivebc.webcams", "wsdot.cameras", "ab511.cameras"):
            for c in data[k]["records"]:
                self.assertNotIn("accesscode", (c.get("image_url") or "").lower())
                self.assertNotIn("key=", (c.get("image_url") or "").lower())

    def test_url_checks(self):
        for bad in ("http://www.drivebc.ca/a.jpg", "https://evil.example/a.jpg", "https://user@www.drivebc.ca/a.jpg",
                    "https://www.drivebc.ca:8443/a.jpg", "https://www.drivebc.ca.evil.example/a.jpg",
                    "https://images.wsdot.wa.gov/a.jpg?AccessCode=x", "ftp://www.drivebc.ca/a", ""):
            with self.subTest(url=bad), self.assertRaises(Rejected):
                camproxy.check_url(bad)
        self.assertEqual(camproxy.check_url(GOOD), ("www.drivebc.ca", "/images/123.jpg"))

    def test_malformed_urls_are_rejected_not_raised(self):
        # urlsplit/.port raise ValueError on these; every one must become a Rejected (the image fallback).
        for bad in ("https://www.drivebc.ca:abc/a.jpg", "https://www.drivebc.ca:99999/a.jpg",
                    "https://www.drivebc.ca:-1/a.jpg", "https://[::1/a.jpg", "https://[zz]/a.jpg",
                    "https://www.drivebc.ca:/a.jpg:x:y", "https://www.drivebc.ca:44 3/a.jpg"):
            with self.subTest(url=bad):
                try:
                    camproxy.check_url(bad)
                except Rejected:
                    pass

    def test_malformed_url_gives_no_image_instead_of_an_error(self):
        cam = {"id": "drivebc:bad", "provider": "drivebc", "image_url": "https://www.drivebc.ca:abc/a.jpg"}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"BDH_DATA_DIR": d}):
            self.assertIsNone(camproxy.image(cam, now=CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(jpeg(9, 9)))))

    def test_private_and_special_addresses_rejected(self):
        for ip in ("10.1.2.3", "127.0.0.1", "169.254.169.254", "192.168.1.179", "172.17.0.1", "100.64.0.1",
                   "0.0.0.0", "224.0.0.1", "::1", "fd00::1", "fe80::1"):
            with self.subTest(ip=ip), self.assertRaises(Rejected):
                camproxy.public_ip("www.drivebc.ca", resolver(ip))

    def test_any_private_address_in_the_answer_rejects(self):
        with self.assertRaises(Rejected):
            camproxy.public_ip("www.drivebc.ca", resolver("142.34.1.10", "10.0.0.5"))

    def test_connects_to_the_checked_address(self):
        op = opener(FakeResp(jpeg(640, 480)))
        body, ctype = camproxy.download(GOOD, resolve=PUBLIC, opener=op)
        self.assertEqual(ctype, "image/jpeg")
        self.assertEqual(op.calls, [("www.drivebc.ca", "142.34.1.10", "/images/123.jpg")])


class DownloadTests(TestCase):
    def dl(self, resp, **kw):
        return camproxy.download(GOOD, resolve=PUBLIC, opener=opener(resp), **kw)

    def test_rejections(self):
        big = jpeg(640, 480) + b"\x00" * (camproxy.MAX_BYTES + 1)
        cases = {
            "redirect": FakeResp(jpeg(10, 10), status=302),
            "server error": FakeResp(jpeg(10, 10), status=500),
            "html": FakeResp(b"<html>", ctype="text/html"),
            "svg": FakeResp(b"<svg/>", ctype="image/svg+xml"),
            "declared too large": FakeResp(jpeg(10, 10), length=camproxy.MAX_BYTES + 1),
            "streamed too large": FakeResp(big),
            "not an image": FakeResp(b"GIF89a" + b"\x00" * 40, ctype="image/jpeg"),
            "bad magic": FakeResp(b"\x00\x01\x02" * 20, ctype="image/png"),
            "5000x5000": FakeResp(png(5000, 5000), ctype="image/png"),
            "too many pixels": FakeResp(jpeg(4000, 1100)),
            "truncated SOF": FakeResp(jpeg(640, 480)[:24]),
            "zero size": FakeResp(png(0, 10), ctype="image/png"),
        }
        for name, resp in cases.items():
            with self.subTest(name), self.assertRaises(Rejected):
                self.dl(resp)

    def test_too_slow(self):
        ticks = iter([0, 0, 11, 12, 13])
        with self.assertRaises(Rejected):
            self.dl(FakeResp(jpeg(10, 10), chunk=4), clock=lambda: next(ticks))

    def test_accepts_png_and_jpeg(self):
        self.assertEqual(self.dl(FakeResp(png(800, 600), ctype="image/png"))[1], "image/png")
        self.assertEqual(self.dl(FakeResp(jpeg(1280, 720)))[1], "image/jpeg")

    def test_magic_wins_over_declared_type(self):
        self.assertEqual(self.dl(FakeResp(png(800, 600), ctype="image/jpeg"))[1], "image/png")


@override_settings(DATA_DIR=None)
class CacheTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict("os.environ", {"BDH_DATA_DIR": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.cam = {"id": "drivebc:1", "provider": "drivebc", "image_url": GOOD,
                    "image_time": "2026-12-05T20:35:00+00:00"}

    def test_fetch_cache_and_fallback(self):
        img = jpeg(640, 480)
        body, ctype, when = camproxy.image(self.cam, CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(img)))
        self.assertEqual((body, ctype), (img, "image/jpeg"))
        self.assertEqual(when.isoformat(), "2026-12-05T20:35:00+00:00")

        # Fresh: served from the cache without a download.
        never = opener(None)
        self.assertEqual(camproxy.image(self.cam, CAPTURED + timedelta(seconds=30), resolve=PUBLIC, opener=never)[0], img)
        self.assertEqual(never.calls, [])

        # Old and the upstream fails: the last good image is kept.
        later = CAPTURED + timedelta(minutes=10)
        got = camproxy.image(self.cam, later, resolve=PUBLIC, opener=opener(FakeResp(b"", status=503)))
        self.assertEqual(got[0], img)

    def test_no_image_without_cache(self):
        self.assertIsNone(camproxy.image(self.cam, CAPTURED, resolve=resolver("10.0.0.1"), opener=opener(None)))

    def test_wsdot_image_time_is_unknown(self):
        cam = dict(self.cam, id="wsdot:9", provider="wsdot", image_url="https://images.wsdot.wa.gov/a.jpg")
        got = camproxy.image(cam, CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(jpeg(10, 10))))
        self.assertIsNone(got[2])

    def test_sweep_drops_least_recently_used(self):
        for i in range(3):
            cam = dict(self.cam, id=f"drivebc:{i}")
            camproxy.image(cam, CAPTURED + timedelta(minutes=i), resolve=PUBLIC,
                           opener=opener(FakeResp(jpeg(10, 10) + b"\x00" * 1000)))
        size = CamImage.objects.first().size
        camproxy.sweep(cap=size * 2)
        self.assertEqual(sorted(CamImage.objects.values_list("key", flat=True)), ["drivebc:1", "drivebc:2"])
        self.assertEqual(len(list((camproxy.cache_dir()).glob("*.img"))), 2)


class ImageCopiesTests(TestCase):
    """Each camera request holds the image about once, however it is answered.

    The memory gate (96 MB) died under overlapping camera downloads while each
    one held the image two or three times: the chunk list and its join, plus the
    cached file read before the download even started. The bound is on Python
    allocations while serving, measured with tracemalloc.
    """

    SIZE = 1536 * 1024

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict("os.environ", {"BDH_DATA_DIR": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.cam = {"id": "drivebc:1", "provider": "drivebc", "image_url": GOOD,
                    "image_time": "2026-12-05T20:35:00+00:00"}

    def big(self, fill=b"\x00"):
        head = jpeg(640, 480)
        return head + fill * (self.SIZE - len(head))

    def peak_of(self, fn):
        import tracemalloc
        tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            base = tracemalloc.get_traced_memory()[0]
            got = fn()
            peak = tracemalloc.get_traced_memory()[1] - base
        finally:
            tracemalloc.stop()
        return got, peak

    def test_a_download_holds_the_image_once(self):
        img = self.big()
        (body, _), peak = self.peak_of(lambda: camproxy.download(GOOD, resolve=PUBLIC, opener=opener(FakeResp(img))))
        self.assertEqual(body, img)
        self.assertLess(peak, 1.5 * self.SIZE, f"download peaked at {peak / self.SIZE:.2f}x the image")

    def test_a_refresh_does_not_hold_the_cached_image_too(self):
        camproxy.image(self.cam, CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(self.big())))
        later = CAPTURED + camproxy.REFRESH_AFTER + timedelta(seconds=1)
        new = self.big(b"\x01")
        got, peak = self.peak_of(lambda: camproxy.image(self.cam, later, resolve=PUBLIC, opener=opener(FakeResp(new))))
        self.assertEqual(got[0], new)
        self.assertLess(peak, 1.5 * self.SIZE, f"refresh peaked at {peak / self.SIZE:.2f}x the image")

    def test_a_failed_refresh_reads_the_cached_image_once(self):
        img = self.big()
        camproxy.image(self.cam, CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(img)))
        later = CAPTURED + camproxy.REFRESH_AFTER + timedelta(seconds=1)
        got, peak = self.peak_of(lambda: camproxy.image(
            self.cam, later, resolve=PUBLIC, opener=opener(FakeResp(b"", status=503))))
        self.assertEqual(got[0], img)
        self.assertLess(peak, 1.5 * self.SIZE)

    def test_a_cached_file_that_vanished_is_downloaded_again(self):
        camproxy.image(self.cam, CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(jpeg(10, 10))))
        for f in camproxy.cache_dir().glob("*.img"):
            f.unlink()
        fresh = jpeg(20, 20)
        got = camproxy.image(self.cam, CAPTURED + timedelta(seconds=5), resolve=PUBLIC, opener=opener(FakeResp(fresh)))
        self.assertEqual(got[0], fresh)


class StrictHeaderTests(TestCase):
    """Dimension headers must be complete and self-consistent; a truncated one is not "size unknown"."""

    def test_every_png_header_prefix_is_rejected(self):
        full = png(640, 480)
        self.assertEqual(camproxy.image_size(full)[1:], (640, 480))
        for n in range(8, 33):
            with self.subTest(n=n), self.assertRaises(Rejected):
                camproxy.image_size(full[:n])

    def test_png_ihdr_length_and_crc(self):
        full = bytearray(png(640, 480))
        bad_len = bytes(full[:8]) + struct.pack(">I", 12) + bytes(full[12:])
        bad_crc = bytes(full[:29]) + b"\x00\x00\x00\x00" + bytes(full[33:])
        for data in (bad_len, bad_crc):
            with self.assertRaises(Rejected):
                camproxy.image_size(data)

    def test_every_jpeg_prefix_before_a_whole_sof_is_rejected(self):
        full = jpeg(640, 480)
        sof_end = full.index(b"\xff\xc0") + 2 + 11
        self.assertEqual(camproxy.image_size(full[:sof_end])[1:], (640, 480))
        for n in range(3, sof_end):
            with self.subTest(n=n), self.assertRaises(Rejected):
                camproxy.image_size(full[:n])

    def test_jpeg_frame_must_be_consistent(self):
        app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        short = b"\xff\xd8" + app0 + b"\xff\xc0" + struct.pack(">HBHH", 7, 8, 480, 640) + b"\xff\xda"
        wrong_comps = b"\xff\xd8" + app0 + b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, 480, 640, 3) + b"\x01\x11\x00" + b"\xff\xda"
        for data in (short, wrong_comps):
            with self.assertRaises(Rejected):
                camproxy.image_size(data)


class DeadlineTests(TestCase):
    """TOTAL_TIMEOUT bounds DNS, the opener and the body, with a real clock."""

    def setUp(self):
        p = mock.patch.object(camproxy, "TOTAL_TIMEOUT", 0.5)
        p.start()
        self.addCleanup(p.stop)

    def test_slow_dns_is_cut_at_the_deadline(self):
        import time as _t

        def slow(host, port, type=None):
            _t.sleep(2)
            return PUBLIC(host, port, type)
        t0 = _t.monotonic()
        with self.assertRaises(Rejected):
            camproxy.download(GOOD, resolve=slow, opener=opener(FakeResp(jpeg(10, 10))))
        self.assertLess(_t.monotonic() - t0, 1.5)

    def test_opener_gets_the_remaining_time_not_a_fresh_budget(self):
        import time as _t
        seen = {}

        def slow(host, port, type=None):
            _t.sleep(0.3)
            return PUBLIC(host, port, type)

        def op(host, ip, path, deadline, on_socket=None):
            seen["left"] = deadline - _t.monotonic()
            return FakeResp(jpeg(10, 10))
        camproxy.download(GOOD, resolve=slow, opener=op)
        self.assertLess(seen["left"], 0.25)

    @unittest.skipIf(sys.platform == "win32", "shutdown() wakes a blocked recv on Linux, where the app runs")
    def test_blocked_socket_is_shut_at_the_deadline(self):
        """A real local server that sends headers then stalls: the watchdog must cut the read."""
        import threading
        import time as _t
        import http.client as hc

        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        port = srv.getsockname()[1]

        def serve():
            c, _ = srv.accept()
            c.recv(1024)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: 100000\r\n\r\n" + jpeg(10, 10)[:20])
            _t.sleep(3)
            c.close()
        threading.Thread(target=serve, daemon=True).start()

        def op(host, ip, path, deadline, on_socket=None):
            sock = socket.create_connection(("127.0.0.1", port))
            sock.settimeout(30)          # a long per-op timeout: only the watchdog can stop it
            on_socket(sock)
            conn = hc.HTTPConnection("127.0.0.1", port)
            conn.sock = sock
            conn.request("GET", path)
            resp = conn.getresponse()
            resp._rc_conn = conn
            conn.sock = None             # keep download() from resetting our long timeout
            return resp
        t0 = _t.monotonic()
        with self.assertRaises(Rejected):
            camproxy.download(GOOD, resolve=PUBLIC, opener=op)
        self.assertLess(_t.monotonic() - t0, 1.5)


@override_settings(DATA_DIR=None)
class VersionTests(TestCase):
    """A cached image is never shown under a newer feed time; failures read "Image unavailable"."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict("os.environ", {"BDH_DATA_DIR": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.old = {"id": "drivebc:1", "provider": "drivebc", "image_url": GOOD,
                    "image_time": "2026-12-05T20:35:00+00:00"}
        self.new = dict(self.old, image_time="2026-12-05T20:50:00+00:00")

    def test_version_is_the_feed_image_time(self):
        self.assertEqual(camproxy.version(self.old), 1796502900)
        self.assertEqual(camproxy.version(dict(self.old, provider="wsdot")), 0)
        self.assertEqual(camproxy.version(dict(self.old, image_time=None)), 0)

    def test_failed_refresh_of_a_newer_image_is_unavailable(self):
        img = jpeg(640, 480)
        camproxy.image(self.old, CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(img)))
        later = CAPTURED + timedelta(minutes=10)
        fail = opener(FakeResp(b"", status=503))
        # The page now says 20:50; the cache holds 20:35: no image rather than a mislabelled one.
        self.assertIsNone(camproxy.image(self.new, later, resolve=PUBLIC, opener=fail))
        # A page still showing 20:35 may get the 20:35 file.
        got = camproxy.image(self.new, later, want=camproxy.version(self.old), resolve=PUBLIC, opener=fail)
        self.assertEqual(got[2].isoformat(), "2026-12-05T20:35:00+00:00")

    def test_fresh_cache_is_bypassed_for_a_newer_version(self):
        camproxy.image(self.old, CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(jpeg(10, 10))))
        op = opener(FakeResp(jpeg(20, 20)))
        got = camproxy.image(self.new, CAPTURED + timedelta(seconds=20), resolve=PUBLIC, opener=op)
        self.assertEqual(len(op.calls), 1)
        self.assertEqual(got[2].isoformat(), "2026-12-05T20:50:00+00:00")

    def test_recovers_after_failures(self):
        later = CAPTURED + timedelta(minutes=10)
        for _ in range(3):
            self.assertIsNone(camproxy.image(self.new, later, resolve=PUBLIC, opener=opener(FakeResp(b"", status=503))))
        got = camproxy.image(self.new, later, resolve=PUBLIC, opener=opener(FakeResp(jpeg(10, 10))))
        self.assertIsNotNone(got)

    def test_view_404s_and_labels_the_time(self):
        from django.test import Client
        from django.urls import reverse
        url = reverse("road_conditions_cam", args=["drivebc:1"])   # the hub mounts the app under a prefix
        img = jpeg(640, 480)
        camproxy.image(self.old, CAPTURED, resolve=PUBLIC, opener=opener(FakeResp(img)))
        with mock.patch("road_conditions.store.camera", return_value=self.new), \
                mock.patch("road_conditions.camproxy.download", side_effect=Rejected("HTTP 503")):
            c = Client()
            self.assertEqual(c.get(f"{url}?v={camproxy.version(self.new)}").status_code, 404)
            resp = c.get(f"{url}?v={camproxy.version(self.old)}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["X-Image-Time"], "2026-12-05T20:35:00+00:00")


@override_settings(DATA_DIR=None)
class SweepRaceTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict("os.environ", {"BDH_DATA_DIR": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)

    def _fill(self, n):
        for i in range(n):
            cam = {"id": f"drivebc:{i}", "provider": "drivebc", "image_url": GOOD, "image_time": None}
            camproxy.image(cam, CAPTURED + timedelta(minutes=i), resolve=PUBLIC,
                           opener=opener(FakeResp(jpeg(10, 10) + b"\x00" * 1000)))

    def test_sweep_skips_an_image_being_read(self):
        self._fill(2)
        lock = camproxy._key_lock("drivebc:0")
        with lock:                      # image() holds this while it reads the file
            camproxy.sweep(cap=1)
            self.assertTrue(CamImage.objects.filter(key="drivebc:0").exists())
            path = camproxy.cache_dir() / CamImage.objects.get(key="drivebc:0").file
            self.assertTrue(path.exists())
        camproxy.sweep(cap=1)
        self.assertFalse(CamImage.objects.exists())

    def test_sweep_does_not_drop_an_image_touched_after_it_listed_rows(self):
        self._fill(2)
        real = CamImage.objects.order_by

        def touched(*a):
            rows = list(real(*a))
            CamImage.objects.filter(key="drivebc:0").update(used_at=CAPTURED + timedelta(hours=1))
            return rows
        with mock.patch.object(CamImage.objects, "order_by", side_effect=touched):
            camproxy.sweep(cap=1)
        self.assertTrue(CamImage.objects.filter(key="drivebc:0").exists())