"""Camera images through the hub's egress proxy, with no DNS in the app.

On a real hub an outbound app has no resolver of its own: only the egress proxy
named in HTTPS_PROXY can reach the internet. These tests run a real CONNECT
proxy and a real TLS origin on 127.0.0.1, make every name lookup in this
process fail (numeric addresses still work, as they do without DNS), and check
that an image is still served, that TLS is verified for the camera host, and
that the allowlist is applied before the proxy is touched.

The TLS fixtures are test-only: a throwaway CA (its key was discarded) and a
leaf for www.drivebc.ca signed by it.
"""
from __future__ import annotations

import socket
import ssl
import tempfile
import threading
from pathlib import Path
from unittest import mock

from django.test import TestCase, override_settings

from road_conditions import camproxy
from road_conditions.camproxy import Rejected

from .helpers import CAPTURED
from .test_camproxy import jpeg

FIX = Path(__file__).resolve().parent / "fixtures"
CA = FIX / "tls_test_ca.pem"
LEAF = FIX / "tls_test_drivebc.pem"
IMG = jpeg(640, 480)
_real_getaddrinfo = socket.getaddrinfo


def no_dns(host, *args, **kw):
    """getaddrinfo with no resolver: numeric hosts work, names fail."""
    try:
        socket.inet_pton(socket.AF_INET, host)
    except (OSError, TypeError):
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution") from None
    return _real_getaddrinfo(host, *args, **kw)


class _Server:
    """A listening socket on 127.0.0.1 with one thread per connection."""

    def __init__(self, handle):
        self.handle, self.accepted = handle, 0
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.accepted += 1
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        try:
            conn.settimeout(5)
            self.handle(conn)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.sock.close()


def _read_head(conn):
    head = b""
    while b"\r\n\r\n" not in head:
        b = conn.recv(1024)
        if not b:
            break
        head += b
    return head


class Origin(_Server):
    """An HTTPS camera host presenting the www.drivebc.ca test certificate."""

    def __init__(self, body=IMG):
        self.body, self.paths = body, []
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(LEAF)
        super().__init__(self._serve)

    def _serve(self, raw):
        with self.ctx.wrap_socket(raw, server_side=True) as conn:
            head = _read_head(conn)
            line = head.split(b"\r\n", 1)[0].split()
            self.paths.append((line[1].decode(), _header(head, b"host")))
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: "
                         + str(len(self.body)).encode() + b"\r\nConnection: close\r\n\r\n" + self.body)


def _header(head, name):
    for line in head.split(b"\r\n")[1:]:
        k, _, v = line.partition(b":")
        if k.strip().lower() == name:
            return v.strip().decode()
    return None


class ConnectProxy(_Server):
    """A CONNECT-only proxy that resolves names itself (here: every name maps to the origin)."""

    def __init__(self, origin_port, answer=b"200 Connection established"):
        self.origin_port, self.answer, self.targets = origin_port, answer, []
        super().__init__(self._serve)

    def _serve(self, conn):
        head = _read_head(conn)
        method, target = head.split(b"\r\n", 1)[0].split()[:2]
        self.targets.append((method.decode(), target.decode()))
        if not self.answer.startswith(b"200"):
            conn.sendall(b"HTTP/1.1 " + self.answer + b"\r\nContent-Length: 0\r\n\r\n")
            return
        up = socket.create_connection(("127.0.0.1", self.origin_port), timeout=5)
        conn.sendall(b"HTTP/1.1 " + self.answer + b"\r\nVia: test\r\n\r\n")

        def pump(a, b):
            try:
                while True:
                    d = a.recv(65536)
                    if not d:
                        break
                    b.sendall(d)
            except OSError:
                pass
            finally:
                for s in (a, b):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

        t = threading.Thread(target=pump, args=(up, conn), daemon=True)
        t.start()
        pump(conn, up)
        t.join(5)
        up.close()


def test_ctx():
    """Full verification (chain + host name) against the test CA instead of the system store."""
    ctx = ssl.create_default_context(cafile=str(CA))
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    return ctx


class ProxyTunnelTests(TestCase):
    def setUp(self):
        self.origin = Origin()
        self.proxy = ConnectProxy(self.origin.port)
        self.addCleanup(self.origin.close)
        self.addCleanup(self.proxy.close)
        env = {"HTTPS_PROXY": f"http://127.0.0.1:{self.proxy.port}", "HTTP_PROXY": f"http://127.0.0.1:{self.proxy.port}",
               "NO_PROXY": "127.0.0.1,localhost"}
        for p in (mock.patch.dict("os.environ", env),
                  mock.patch("socket.getaddrinfo", side_effect=no_dns),
                  mock.patch.object(camproxy, "_tls_context", test_ctx)):
            p.start()
            self.addCleanup(p.stop)

    def test_no_dns_image_served_through_connect(self):
        with self.assertRaises(socket.gaierror):           # the app really has no DNS here
            socket.getaddrinfo("www.drivebc.ca", 443)
        body, ctype = camproxy.download("https://www.drivebc.ca/images/123.jpg")
        self.assertEqual((body, ctype), (IMG, "image/jpeg"))
        self.assertEqual(self.proxy.targets, [("CONNECT", "www.drivebc.ca:443")])
        self.assertEqual(self.origin.paths, [("/images/123.jpg", "www.drivebc.ca")])

    @override_settings(DATA_DIR=None)
    def test_no_dns_image_cached_and_served_by_image(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {"BDH_DATA_DIR": tmp}):
            cam = {"id": "drivebc:1", "provider": "drivebc", "image_url": "https://www.drivebc.ca/images/1.jpg",
                   "image_time": "2026-12-05T20:35:00+00:00"}
            body, ctype, _ = camproxy.image(cam, CAPTURED)
        self.assertEqual((body, ctype), (IMG, "image/jpeg"))

    def test_tls_is_verified_for_the_camera_host(self):
        # The proxy hands images.wsdot.wa.gov to a server whose certificate is for www.drivebc.ca.
        with self.assertRaises(Rejected) as cm:
            camproxy.download("https://images.wsdot.wa.gov/nw/090vc04900.jpg")
        self.assertIn("SSL", str(cm.exception))
        self.assertEqual(self.origin.paths, [])

    def test_untrusted_ca_rejected(self):
        with mock.patch.object(camproxy, "_tls_context", ssl.create_default_context), \
                self.assertRaises(Rejected) as cm:
            camproxy.download("https://www.drivebc.ca/images/123.jpg")
        self.assertIn("SSL", str(cm.exception))

    def test_proxy_refusal_rejected(self):
        self.proxy.answer = b"403 Forbidden"
        with self.assertRaises(Rejected) as cm:
            camproxy.download("https://www.drivebc.ca/images/123.jpg")
        self.assertEqual(str(cm.exception), "proxy refused 403")
        self.assertEqual(self.origin.accepted, 0)

    def test_allowlist_checked_before_the_proxy(self):
        for url in ("https://evil.example/x.jpg", "http://www.drivebc.ca/x.jpg",
                    "https://www.drivebc.ca:8443/x.jpg", "https://www.drivebc.ca.evil.example/x.jpg"):
            with self.subTest(url=url), self.assertRaises(Rejected):
                camproxy.download(url)
        self.assertEqual(self.proxy.accepted, 0)

    def test_silent_proxy_hits_the_deadline(self):
        silent = _Server(lambda conn: conn.recv(65536) and threading.Event().wait(3))
        self.addCleanup(silent.close)
        t = [0.0]

        def clock():
            t[0] += 0.5
            return t[0]

        with mock.patch.dict("os.environ", {"HTTPS_PROXY": f"http://127.0.0.1:{silent.port}"}), \
                mock.patch.object(camproxy, "TOTAL_TIMEOUT", 2), self.assertRaises(Rejected):
            camproxy.download("https://www.drivebc.ca/images/123.jpg", clock=clock)


class OutboundAuditTests(TestCase):
    """Every other outbound call goes through requests, which uses the egress proxy from the env."""

    def test_only_camproxy_opens_sockets(self):
        import re
        root = Path(camproxy.__file__).resolve().parent
        for f in root.rglob("*.py"):
            if "tests" in f.parts or f.name == "camproxy.py":
                continue
            src = f.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"^\s*(import socket|from socket|import http\.client|import urllib3|import httpx)"
                                        r"|urlopen\(|create_connection\(|getaddrinfo\(", src, re.M), f.name)

    def test_feed_client_uses_the_env_proxy(self):
        import requests

        from road_conditions.providers.base import Http
        http = Http()
        self.assertTrue(http.session.trust_env)
        env = {"HTTPS_PROXY": "http://10.213.11.254:3128", "NO_PROXY": "10.213.11.254,localhost,127.0.0.1"}
        with mock.patch.dict("os.environ", env):
            for url in ("https://api.open511.gov.bc.ca/events", "https://www.drivebc.ca/api/webcams/",
                        "https://wsdot.wa.gov/Traffic/api/", "https://bwt.cbp.gov/api/bwtnew",
                        "https://www.cbsa-asfc.gc.ca/bwt-taf/bwt-eng.csv",
                        "https://supercharge.info/service/supercharge/allSites",
                        "https://router.project-osrm.org/route/v1/driving/", "https://photon.komoot.io/api/"):
                self.assertEqual(requests.utils.get_environ_proxies(url).get("https"), env["HTTPS_PROXY"], url)


class ProxyForTests(TestCase):
    def test_env_parsing(self):
        p = camproxy.proxy_for("www.drivebc.ca", {"HTTPS_PROXY": "http://10.213.11.254:3128"})
        self.assertEqual((p.host, p.port, p.auth), ("10.213.11.254", 3128, None))
        p = camproxy.proxy_for("www.drivebc.ca", {"http_proxy": "10.0.0.1"})
        self.assertEqual((p.host, p.port), ("10.0.0.1", 3128))
        p = camproxy.proxy_for("www.drivebc.ca", {"https_proxy": "http://u:p%40ss@h:8080"})
        self.assertEqual((p.host, p.port), ("h", 8080))
        self.assertTrue(p.auth.startswith("Basic "))
        self.assertNotIn("p@ss", repr(p))

    def test_no_proxy(self):
        self.assertIsNone(camproxy.proxy_for("www.drivebc.ca", {}))
        hub = {"HTTPS_PROXY": "http://10.213.11.254:3128", "NO_PROXY": "10.213.11.254,10.213.11.253,localhost,127.0.0.1"}
        self.assertIsNotNone(camproxy.proxy_for("www.drivebc.ca", hub))
        self.assertIsNone(camproxy.proxy_for("www.drivebc.ca", dict(hub, NO_PROXY=".drivebc.ca")))
        self.assertIsNone(camproxy.proxy_for("www.drivebc.ca", dict(hub, NO_PROXY="*")))
        self.assertIsNotNone(camproxy.proxy_for("www.drivebc.ca", dict(hub, NO_PROXY="bc.ca.evil")))

    def test_https_proxy_scheme_refused(self):
        with self.assertRaises(Rejected):
            camproxy.proxy_for("www.drivebc.ca", {"HTTPS_PROXY": "https://proxy:443"})

    def test_direct_path_without_proxy_still_pins_public_ip(self):
        calls = []

        def op(host, ip, path, deadline, on_socket=None):
            calls.append(ip)
            raise OSError("stop")

        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(Rejected):
                camproxy.download("https://www.drivebc.ca/x.jpg", opener=op,
                                  resolve=lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))])
            camproxy.download.__defaults__  # noqa: B018
            with self.assertRaises(Rejected):
                camproxy.download("https://www.drivebc.ca/x.jpg", opener=op,
                                  resolve=lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.34.1.10", 443))])
        self.assertEqual(calls, ["142.34.1.10"])
