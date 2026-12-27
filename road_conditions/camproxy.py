"""Camera image proxy: fetch, validate, cache and serve upstream camera stills.

Image URLs come from public feeds, so they are untrusted:

* only cameras matched to a current trip are served (no open proxy);
* HTTPS to an exact host allowlist, checked before anything is opened;
* behind the hub's egress proxy (``HTTPS_PROXY``; app containers on a real hub
  have no DNS of their own) we tunnel with ``CONNECT <host>:443`` and verify
  TLS for the host end to end; the proxy resolves the name and the hub's
  egress firewall is what keeps it off the LAN;
* with no proxy, the host is resolved here and every address must be public,
  then we connect to that address (SNI and Host keep the name), so DNS can't
  steer us inside the LAN;
* no redirects, 5 s connect, 10 s total, 2 MB cap while streaming;
* JPEG/PNG only, checked by magic bytes and a header reader (no decoding):
  at most 4096 px a side and 4 MP;
* at most 3 downloads at once, one per camera (concurrent misses wait for it).

Files live under ``<data>/cams`` with a 40 MB least-recently-used cap.
"""
from __future__ import annotations

import hashlib
import http.client
import io
import ipaddress
import logging
import os
import socket
import ssl
import struct
import tempfile
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .models import CamImage

log = logging.getLogger(__name__)

# Every image host in the recorded feeds (pinned by test_camproxy). A new host is a code change.
ALLOWED_HOSTS = frozenset({"www.drivebc.ca", "images.wsdot.wa.gov", "511.alberta.ca"})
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


class ProxyRefused(ConnectionError):
    """The egress proxy answered CONNECT with something other than 200."""


# ── URL and address checks ──

def check_url(url):
    """``(host, path)`` for an allowed HTTPS URL, else :class:`Rejected`."""
    try:
        # urlsplit raises on a bad IPv6 literal, .port on a non-numeric or out-of-range port.
        parts = urlsplit(url or "")
        port = parts.port
        host = (parts.hostname or "").lower()
    except ValueError:
        raise Rejected("bad url") from None
    if parts.scheme != "https":
        raise Rejected("not https")
    if parts.username or parts.password or port not in (None, 443):
        raise Rejected("bad authority")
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
    """``(content_type, width, height)`` from a complete dimension-bearing header, or :class:`Rejected`.

    PNG: the first chunk must be a whole IHDR (length 13, CRC correct). JPEG:
    markers are walked to a start-of-frame segment that is entirely present
    and self-consistent (length covers its components). No decoding.
    """
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        if len(data) < 33 or data[12:16] != b"IHDR" or struct.unpack(">I", data[8:12])[0] != 13:
            raise Rejected("bad PNG header")
        if struct.unpack(">I", data[29:33])[0] != zlib.crc32(data[12:29]):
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
        if seg < 2 or i + 2 + seg > n:
            raise Rejected("bad JPEG segment")
        if marker in _SOF:
            if seg < 8:
                raise Rejected("bad JPEG frame")
            precision, h, w, comps = struct.unpack(">BHHB", data[i + 4:i + 10])
            if precision not in (8, 12, 16) or comps < 1 or seg != 8 + 3 * comps:
                raise Rejected("bad JPEG frame")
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

_dns_pool = None
_dns_guard = threading.Lock()


def _resolve_by(host, resolve, timeout):
    """``public_ip`` with a real time limit: getaddrinfo can't be interrupted, so it
    runs in a small pool and the caller stops waiting at the deadline."""
    global _dns_pool
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

    if timeout <= 0:
        raise Rejected("too slow")
    with _dns_guard:
        if _dns_pool is None:
            _dns_pool = ThreadPoolExecutor(2, thread_name_prefix="rc-dns")
    fut = _dns_pool.submit(public_ip, host, resolve)
    try:
        return fut.result(timeout=timeout)
    except FutureTimeout:
        raise Rejected("DNS too slow") from None


class Proxy:
    """An HTTP proxy to tunnel through: ``host``, ``port`` and an optional Basic credential."""

    def __init__(self, host, port, auth=None):
        self.host, self.port, self.auth = host, port, auth

    def __repr__(self):
        return f"Proxy({self.host}:{self.port})"


def proxy_for(host, env=None):
    """The egress proxy for ``https://<host>`` from the environment, or None (connect directly).

    Reads ``HTTPS_PROXY``/``https_proxy`` (then ``HTTP_PROXY``) and honours ``NO_PROXY``.
    """
    import base64
    from urllib.parse import unquote

    env = os.environ if env is None else env
    proxies = {}
    for scheme in ("https", "http"):
        value = env.get(f"{scheme}_proxy") or env.get(f"{scheme.upper()}_PROXY")
        if value:
            proxies[scheme] = value
    url = proxies.get("https") or proxies.get("http")
    if not url:
        return None
    no_proxy = env.get("no_proxy") or env.get("NO_PROXY") or ""
    if no_proxy and _bypass(host, no_proxy):
        return None
    if "://" not in url:
        url = "http://" + url
    parts = urlsplit(url)
    try:
        port = parts.port or 3128
    except ValueError:
        raise Rejected("unsupported proxy") from None
    if parts.scheme != "http" or not parts.hostname:
        raise Rejected("unsupported proxy")
    # The supervisor hands apps a numeric proxy address. A name would need a lookup that no
    # deadline can interrupt (and the app may have no DNS), so it is refused, not resolved.
    try:
        proxy_ip = ipaddress.ip_address(parts.hostname)
    except ValueError:
        raise Rejected("proxy must be an IP address") from None
    auth = None
    if parts.username:
        raw = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
        auth = "Basic " + base64.b64encode(raw.encode()).decode()
    return Proxy(str(proxy_ip), port, auth)


def _bypass(host, no_proxy):
    for entry in (e.strip().lower().lstrip(".") for e in no_proxy.split(",")):
        if entry == "*" or (entry and (host == entry or host.endswith("." + entry))):
            return True
    return False


MAX_PROXY_HEADER = 8192


def _connect_tunnel(proxy, host, left, on_socket):
    """A socket to ``host:443`` tunnelled through ``proxy`` (HTTP CONNECT), not yet TLS."""
    # One numeric address, one attempt, no name lookup: the connect can't outlive the deadline.
    family = socket.AF_INET6 if ipaddress.ip_address(proxy.host).version == 6 else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    if on_socket:
        on_socket(sock)
    try:
        sock.settimeout(min(CONNECT_TIMEOUT, left()))
        sock.connect((proxy.host, proxy.port))
        lines = [f"CONNECT {host}:443 HTTP/1.1", f"Host: {host}:443", f"User-Agent: {USER_AGENT}"]
        if proxy.auth:
            lines.append(f"Proxy-Authorization: {proxy.auth}")
        sock.settimeout(left())
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            sock.settimeout(left())
            # One byte at a time: nothing past the proxy's header may be swallowed,
            # because the TLS handshake starts right after it.
            b = sock.recv(1)
            if not b:
                raise ConnectionError("proxy closed")
            head += b
            if len(head) > MAX_PROXY_HEADER:
                raise ConnectionError("proxy header too long")
        status = head.split(b"\r\n", 1)[0].split()
        if len(status) < 2 or not status[0].startswith(b"HTTP/") or status[1] != b"200":
            raise ProxyRefused(status[1].decode("ascii", "replace")[:3] if len(status) > 1 else "?")
        return sock
    except BaseException:
        sock.close()
        raise


def tls_opener(host, ip, path, deadline, on_socket=None, clock=time.monotonic, proxy=None):
    """GET ``path`` with TLS verified for ``host``; returns an http.client response.

    Connects to ``ip`` directly, or with ``proxy`` through a CONNECT tunnel to
    ``host`` (``ip`` is then None). Every blocking step gets only the time left
    before ``deadline``, and each socket is handed to ``on_socket`` so the
    caller's watchdog can cut it.
    """
    def left():
        rem = deadline - clock()
        if rem <= 0:
            raise socket.timeout("deadline")
        return rem

    if proxy is not None:
        sock = _connect_tunnel(proxy, host, left, on_socket)
    else:
        sock = socket.create_connection((ip, 443), timeout=min(CONNECT_TIMEOUT, left()))
        if on_socket:
            on_socket(sock)
    try:
        sock.settimeout(left())
        tls = _tls_context().wrap_socket(sock, server_hostname=host)
    except (OSError, ssl.SSLError):
        sock.close()
        raise
    if on_socket:
        on_socket(tls)
    tls.settimeout(left())
    conn = http.client.HTTPSConnection(host, 443, timeout=left())
    conn.sock = tls
    conn.request("GET", path, headers={"Host": host, "User-Agent": USER_AGENT, "Accept": "image/jpeg,image/png"})
    resp = conn.getresponse()
    resp._rc_conn = conn
    return resp


class _Watchdog:
    """Shuts every registered socket at the deadline, so no blocking call
    (TLS handshake, a dripped header or body) can outlive it."""

    def __init__(self, seconds):
        self.socks, self.fired = [], False
        self.timer = threading.Timer(max(0.0, seconds), self._fire)
        self.timer.daemon = True
        self.timer.start()

    def add(self, sock):
        self.socks.append(sock)
        if self.fired:
            self._fire()

    def _fire(self):
        self.fired = True
        for s in self.socks:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def cancel(self):
        self.timer.cancel()


def _tls_context():
    """Full verification: the default context checks the chain and the host name."""
    return ssl.create_default_context()


_ENV = object()


def download(url, resolve=socket.getaddrinfo, opener=tls_opener, clock=time.monotonic, proxy=_ENV):
    """``(bytes, content_type)`` for a valid image at ``url``, else :class:`Rejected`.

    ``TOTAL_TIMEOUT`` covers everything: DNS, connect, TLS, headers and body.
    ``proxy`` defaults to the environment's egress proxy (see :func:`proxy_for`).
    """
    host, path = check_url(url)                 # the allowlist comes before any connection
    deadline = clock() + TOTAL_TIMEOUT
    if proxy is _ENV:
        proxy = proxy_for(host)
    ip = None if proxy is not None else _resolve_by(host, resolve, deadline - clock())
    dog = _Watchdog(deadline - clock())
    resp = None
    try:
        try:
            if proxy is not None:
                resp = opener(host, ip, path, deadline, dog.add, proxy=proxy)
            else:
                resp = opener(host, ip, path, deadline, dog.add)
        except ProxyRefused as exc:
            raise Rejected(f"proxy refused {exc}") from None
        except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
            raise Rejected("too slow" if dog.fired or clock() >= deadline else type(exc).__name__) from None
        if resp.status != 200:
            raise Rejected(f"HTTP {resp.status}")       # 3xx included: no redirects
        declared = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if declared not in ("image/jpeg", "image/png", "image/jpg"):
            raise Rejected("not an image type")
        length = resp.getheader("Content-Length")
        if length and length.isdigit() and int(length) > MAX_BYTES:
            raise Rejected("image too large")
        read = getattr(resp, "read1", None) or resp.read  # one recv per call, so the deadline is checked
        sock = getattr(getattr(resp, "_rc_conn", None), "sock", None)
        # One growing buffer, not a list of chunks joined at the end: the join
        # held the image twice, and every in-flight download paid that.
        buf, size = io.BytesIO(), 0
        while True:
            rem = deadline - clock()
            if rem <= 0 or dog.fired:
                raise Rejected("too slow")
            if sock is not None:
                sock.settimeout(rem)
            try:
                chunk = read(65536)
            except (OSError, ValueError, http.client.HTTPException) as exc:
                raise Rejected("too slow" if dog.fired or clock() >= deadline else type(exc).__name__) from None
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_BYTES:
                raise Rejected("image too large")
            buf.write(chunk)
            del chunk
        if dog.fired:
            raise Rejected("too slow")
        body = buf.getvalue()       # shares BytesIO's buffer: no second copy
        del buf
    finally:
        dog.cancel()
        if resp is not None:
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


def _read(path):
    """The cached file's bytes, or None if it has gone (a sweep may race us)."""
    try:
        return path.read_bytes()
    except OSError:
        return None


def _parse_time(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def version(cam):
    """The page's image version for a camera: the feed's image time as epoch seconds, or 0 (unknown)."""
    when = _parse_time(cam.get("image_time")) if cam.get("provider") == "drivebc" else None
    return int(when.timestamp()) if when else 0


def _matches(image_time, want):
    """Does an image with ``image_time`` honestly carry the label for version ``want``?

    ``want`` 0 means the page shows "Image time unknown", so any image fits.
    Otherwise the image must be at least as new as the time on the page: an older
    cached file must not appear under a newer feed time.
    """
    if not want:
        return True
    return image_time is not None and int(image_time.timestamp()) >= want


def image(cam, now=None, want=None, **download_kw):
    """``(bytes, content_type, image_time|None)`` for a matched camera record, or None (no image).

    ``want`` is the version on the page (see :func:`version`); a cached image older
    than that is never served under it, so a failed refresh reads "Image unavailable".
    """
    now = now or datetime.now(timezone.utc)
    key = cam["id"]
    want = version(cam) if want is None else want
    with _key_lock(key):
        row = CamImage.objects.filter(key=key).first()
        path = cache_dir() / row.file if row else None
        # The cached file is read only when it is the answer: reading it up front
        # held a second image in memory through every download.
        have = path is not None and path.exists()
        if have and now - row.fetched_at < REFRESH_AFTER and _matches(row.image_time, want):
            cached = _read(path)
            if cached is not None:
                CamImage.objects.filter(pk=row.pk).update(used_at=now)
                return cached, row.content_type, row.image_time
        try:
            with _downloads:
                body, ctype = download(cam["image_url"], **download_kw)
        except Rejected as exc:
            log.info("camera %s: %s", key, exc)
            cached = _read(path) if have and _matches(row.image_time, want) else None
            if cached is not None:
                CamImage.objects.filter(pk=row.pk).update(used_at=now)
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
        total += row.size
        if total > cap:
            keep = False
        if keep:
            continue
        lock = _key_lock(row.key)
        if not lock.acquire(blocking=False):
            continue                # being read or refreshed right now; next sweep
        try:
            # Re-read under the key lock: a refresh may have replaced or touched it.
            cur = CamImage.objects.filter(pk=row.pk).first()
            if cur is None or cur.used_at > row.used_at or cur.file != row.file:
                continue
            (cache_dir() / cur.file).unlink(missing_ok=True)
            cur.delete()
        finally:
            lock.release()
    for row in CamImage.objects.all():
        if not (cache_dir() / row.file).exists():
            lock = _key_lock(row.key)
            if lock.acquire(blocking=False):
                try:
                    if not (cache_dir() / row.file).exists():
                        CamImage.objects.filter(pk=row.pk, file=row.file).delete()
                finally:
                    lock.release()
