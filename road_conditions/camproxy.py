"""Camera image proxy: fetch, validate, cache and serve upstream camera stills.

Image URLs come from public feeds, so they are untrusted:

* only cameras matched to a current trip are served (no open proxy);
* HTTPS to an exact host allowlist; the host is resolved and every address
  must be public, then we connect to that address (SNI and Host keep the
  name), so DNS can't steer us inside the LAN;
* no redirects, 5 s connect, 10 s total, 2 MB cap while streaming;
* JPEG/PNG only, checked by magic bytes and a header reader (no decoding):
  at most 4096 px a side and 4 MP;
* at most 3 downloads at once, one per camera (concurrent misses wait for it).

Files live under ``<data>/cams`` with a 40 MB least-recently-used cap.
"""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import logging
import os
import socket
import ssl
import struct
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .models import CamImage

log = logging.getLogger(__name__)

# Every image host in the recorded feeds (pinned by test_camproxy). A new host is a code change.
ALLOWED_HOSTS = frozenset({"www.drivebc.ca", "images.wsdot.wa.gov"})
MAX_BYTES = 2 * 1024 * 1024
MAX_SIDE = 4096
MAX_PIXELS = 4_000_000
CONNECT_TIMEOUT = 5
TOTAL_TIMEOUT = 10
REFRESH_AFTER = timedelta(seconds=120)
CACHE_CAP = 40 * 1024 * 1024
MAX_DOWNLOADS = 3
USER_AGENT = "bdh-app-road-conditions/0.1 (+https://github.com/blackdiamondhub/bdh-app-road-conditions)"

_downloads = threading.BoundedSemaphore(MAX_DOWNLOADS)
_key_locks: dict = {}
_guard = threading.Lock()


class Rejected(Exception):
    """An image (or its URL) failed a check. The message is a short reason, never the URL."""


# ── URL and address checks ──

def check_url(url):
    """``(host, path)`` for an allowed HTTPS URL, else :class:`Rejected`."""
    parts = urlsplit(url or "")
    if parts.scheme != "https":
        raise Rejected("not https")
    if parts.username or parts.password or parts.port not in (None, 443):
        raise Rejected("bad authority")
    host = (parts.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise Rejected("host not allowed")
    if "accesscode" in url.lower():
        raise Rejected("credential in URL")
    path = parts.path or "/"
    return host, path + (f"?{parts.query}" if parts.query else "")


def public_ip(host, resolve=socket.getaddrinfo):
    """The first address for ``host``; :class:`Rejected` if any address isn't public."""
    try:
        infos = resolve(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise Rejected("DNS failed") from None
    addrs = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            raise Rejected("non-public address")
        addrs.append(str(ip))
    if not addrs:
        raise Rejected("no address")
    return addrs[0]


# ── image header reader ──

_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def image_size(data):
    """``(content_type, width, height)`` from the header bytes, or :class:`Rejected`."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise Rejected("bad PNG header")
        w, h = struct.unpack(">II", data[16:24])
        return "image/png", w, h
    if data[:3] != b"\xff\xd8\xff":
        raise Rejected("not a JPEG or PNG")
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            raise Rejected("bad JPEG marker")
        marker = data[i + 1]
        if marker == 0xFF:          # fill byte
            i += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            i += 2
            continue
        if marker in (0xD9, 0xDA):
            break
        seg = struct.unpack(">H", data[i + 2:i + 4])[0]
        if seg < 2:
            raise Rejected("bad JPEG segment")
        if marker in _SOF:
            if i + 9 > n:
                break
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return "image/jpeg", w, h
        i += 2 + seg
    raise Rejected("no JPEG size")


def check_image(data):
    ctype, w, h = image_size(data)
    if not w or not h:
        raise Rejected("empty image")
    if w > MAX_SIDE or h > MAX_SIDE:
        raise Rejected("image too wide or tall")
    if w * h > MAX_PIXELS:
        raise Rejected("image too many pixels")
    return ctype


# ── download ──

def tls_opener(host, ip, path, timeout):
    """GET ``path`` from ``ip`` with TLS verified for ``host``; returns an http.client response."""
    sock = socket.create_connection((ip, 443), timeout=CONNECT_TIMEOUT)
    try:
        tls = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
    except (OSError, ssl.SSLError):
        sock.close()
        raise
    tls.settimeout(timeout)
    conn = http.client.HTTPSConnection(host, 443, timeout=timeout)
    conn.sock = tls
    conn.request("GET", path, headers={"Host": host, "User-Agent": USER_AGENT, "Accept": "image/jpeg,image/png"})
    resp = conn.getresponse()
    resp._rc_conn = conn
    return resp


def download(url, resolve=socket.getaddrinfo, opener=tls_opener, clock=time.monotonic):
    """``(bytes, content_type)`` for a valid image at ``url``, else :class:`Rejected`."""
    host, path = check_url(url)
    ip = public_ip(host, resolve)
    deadline = clock() + TOTAL_TIMEOUT
    try:
        resp = opener(host, ip, path, TOTAL_TIMEOUT)
    except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
        raise Rejected(type(exc).__name__) from None
    try:
        if resp.status != 200:
            raise Rejected(f"HTTP {resp.status}")       # 3xx included: no redirects
        declared = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if declared not in ("image/jpeg", "image/png", "image/jpg"):
            raise Rejected("not an image type")
        length = resp.getheader("Content-Length")
        if length and length.isdigit() and int(length) > MAX_BYTES:
            raise Rejected("image too large")
        chunks, size = [], 0
        while True:
            if clock() > deadline:
                raise Rejected("too slow")
            try:
                chunk = resp.read(65536)
            except (OSError, http.client.HTTPException) as exc:
                raise Rejected(type(exc).__name__) from None
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_BYTES:
                raise Rejected("image too large")
            chunks.append(chunk)
        body = b"".join(chunks)
    finally:
        try:
            resp.close()
            conn = getattr(resp, "_rc_conn", None)
            if conn is not None:
                conn.close()
        except Exception:  # noqa: BLE001
            pass
    return body, check_image(body)


# ── cache ──

def cache_dir():
    from django.conf import settings

    base = getattr(settings, "DATA_DIR", None) or os.environ.get("BDH_DATA_DIR") or tempfile.gettempdir()
    path = Path(base) / "cams"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _file_for(key):
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".img"


def _key_lock(key):
    with _guard:
        return _key_locks.setdefault(key, threading.Lock())


def _parse_time(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def image(cam, now=None, **download_kw):
    """``(bytes, content_type, image_time|None)`` for a matched camera record, or None (no image)."""
    now = now or datetime.now(timezone.utc)
    key = cam["id"]
    with _key_lock(key):
        row = CamImage.objects.filter(key=key).first()
        path = cache_dir() / row.file if row else None
        cached = path.read_bytes() if path is not None and path.exists() else None
        if cached is not None and now - row.fetched_at < REFRESH_AFTER:
            CamImage.objects.filter(pk=row.pk).update(used_at=now)
            return cached, row.content_type, row.image_time
        try:
            with _downloads:
                body, ctype = download(cam["image_url"], **download_kw)
        except Rejected as exc:
            log.info("camera %s: %s", key, exc)
            if cached is not None:
                return cached, row.content_type, row.image_time
            return None
        name = _file_for(key)
        tmp = cache_dir() / (name + ".part")
        tmp.write_bytes(body)
        os.replace(tmp, cache_dir() / name)
        # Only DriveBC gives a trustworthy image time; anything else is "Image time unknown".
        image_time = _parse_time(cam.get("image_time")) if cam.get("provider") == "drivebc" else None
        CamImage.objects.update_or_create(key=key, defaults={
            "fetched_at": now, "used_at": now, "image_time": image_time, "content_type": ctype,
            "size": len(body), "file": name})
        return body, ctype, image_time


def sweep(cap=CACHE_CAP):
    """Drop least-recently-used images until the cache is under ``cap`` bytes."""
    rows = list(CamImage.objects.order_by("-used_at"))
    total, keep = 0, True
    for row in rows:
        path = cache_dir() / row.file
        if not path.exists():
            row.delete()
            continue
        total += row.size
        if total > cap:
            keep = False
        if not keep:
            path.unlink(missing_ok=True)
            row.delete()
