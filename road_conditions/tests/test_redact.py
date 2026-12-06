"""The WSDOT access code never reaches a log line, a stored error, a fixture or the manifest."""
from __future__ import annotations

import gzip
import http.server
import io
import logging
import re
import threading
from pathlib import Path

from django.test import SimpleTestCase

from road_conditions import redact
from road_conditions.providers import Http, ProviderError

SENTINEL = "SENTINEL-wsdot-7f3a9c"
ROOT = Path(__file__).resolve().parents[2]
FIX = Path(__file__).resolve().parent / "fixtures"


class _Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        code = 500 if "fail" in self.path else 200
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"[]")

    def log_message(self, *a):
        pass


class LogRedactionTests(SimpleTestCase):
    """A real request through requests/urllib3 at DEBUG, captured on the root logger."""

    def setUp(self):
        redact.install()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Quiet)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.buf = io.StringIO()
        handler = logging.StreamHandler(self.buf)
        handler.setFormatter(logging.Formatter("%(name)s %(message)s"))
        root = logging.getLogger()
        old = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, old)

    def url(self, path):
        return f"http://127.0.0.1:{self.srv.server_address[1]}{path}"

    def test_urllib3_request_line_is_scrubbed(self):
        Http().get("wsdot.alerts", self.url("/api/GetAlertsAsJson"), {"AccessCode": SENTINEL})
        out = self.buf.getvalue()
        self.assertIn("AccessCode=REDACTED", out)        # urllib3 really logged the line
        self.assertNotIn(SENTINEL, out)

    def test_failure_paths_are_scrubbed(self):
        with self.assertRaises(ProviderError) as cm:
            Http().get("wsdot.alerts", self.url("/fail"), {"AccessCode": SENTINEL})
        self.assertNotIn(SENTINEL, str(cm.exception))
        log = logging.getLogger("road_conditions.test")
        log.warning("fetch %s failed", self.url(f"/x?AccessCode={SENTINEL}&b=1"))
        try:
            raise OSError(f"connect to /x?accesscode={SENTINEL} refused")
        except OSError:
            log.exception("boom")
        log.error("json %s", {"AccessCode": SENTINEL})
        out = self.buf.getvalue()
        self.assertNotIn(SENTINEL, out)
        self.assertIn("&b=1", out)                        # only the value goes

    def test_scrub_forms(self):
        for text in (f"AccessCode={SENTINEL}", f"accesscode={SENTINEL}&x=1", f"AccessCode%3D{SENTINEL}",
                     f'"AccessCode": "{SENTINEL}"', f"access_code={SENTINEL}"):
            with self.subTest(text=text):
                self.assertNotIn(SENTINEL, redact.scrub(text))


class CommittedFilesTests(SimpleTestCase):
    """No committed fixture, manifest or source file carries an access code value."""

    VALUE = re.compile(rb"(?i)access_?code(?:%3D|=)(?!REDACTED|not-a-real-code|\{|\"|'|\s|&|$)[A-Za-z0-9-]{8,}")

    def _files(self):
        for p in FIX.rglob("*"):
            if p.is_file():
                yield p
        for p in ROOT.rglob("*"):
            if p.is_file() and p.suffix in (".py", ".json", ".yml", ".yaml", ".md", ".toml", ".html", ".txt") \
                    and ".git" not in p.parts and "fixtures" not in p.parts:
                yield p

    def test_no_code_values_anywhere(self):
        seen = 0
        for p in self._files():
            data = p.read_bytes()
            if p.suffix == ".gz":
                data = gzip.decompress(data)
            seen += 1
            with self.subTest(file=str(p.relative_to(ROOT))):
                self.assertIsNone(self.VALUE.search(data))
        self.assertGreater(seen, 15)

    def test_scanner_catches_a_planted_code(self):
        self.assertIsNotNone(self.VALUE.search(b"https://wsdot.wa.gov/x?Access" + b"Code=abcd1234-ef56"))
        self.assertIsNone(self.VALUE.search(b"https://wsdot.wa.gov/x?AccessCode=REDACTED"))
