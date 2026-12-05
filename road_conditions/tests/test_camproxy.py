"""Camera proxy: the host allowlist, address checks, size and type limits, cache fallback."""
from __future__ import annotations

import socket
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

    def open_(host, ip, path, timeout):
        calls.append((host, ip, path))
        return resp
    open_.calls = calls
    return open_


GOOD = "https://www.drivebc.ca/images/123.jpg"
PUBLIC = resolver("142.34.1.10")


class AllowlistTests(TestCase):
    def test_allowlist_is_exactly_the_fixture_hosts(self):
        data = feed_data()
        hosts = {urlsplit(c["image_url"]).hostname for k in ("drivebc.webcams", "wsdot.cameras")
                 for c in data[k]["records"] if c.get("image_url")}
        self.assertEqual(hosts, set(camproxy.ALLOWED_HOSTS))

    def test_no_access_code_in_any_image_url(self):
        data = feed_data()
        for k in ("drivebc.webcams", "wsdot.cameras"):
            for c in data[k]["records"]:
                self.assertNotIn("accesscode", (c.get("image_url") or "").lower())

    def test_url_checks(self):
        for bad in ("http://www.drivebc.ca/a.jpg", "https://evil.example/a.jpg", "https://user@www.drivebc.ca/a.jpg",
                    "https://www.drivebc.ca:8443/a.jpg", "https://www.drivebc.ca.evil.example/a.jpg",
                    "https://images.wsdot.wa.gov/a.jpg?AccessCode=x", "ftp://www.drivebc.ca/a", ""):
            with self.subTest(url=bad), self.assertRaises(Rejected):
                camproxy.check_url(bad)
        self.assertEqual(camproxy.check_url(GOOD), ("www.drivebc.ca", "/images/123.jpg"))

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
