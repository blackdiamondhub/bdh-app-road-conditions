"""The provider interface, the HTTP client and shared parsing helpers."""
from __future__ import annotations

import json
import random
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

USER_AGENT = "bdh-app-road-conditions/0.1 (+https://github.com/blackdiamondhub/bdh-app-road-conditions)"
CONNECT_TIMEOUT = 5
READ_TIMEOUT = 10
MAX_FEED_BYTES = 16 * 1024 * 1024
RETRY_AFTER_CAP = 15 * 60
# A provider refused the vault key (511 Alberta's 400 "Invalid Key", WSDOT's 400/401/403).
KEY_REJECTED = "key rejected"
BACKOFF = (5 * 60, 10 * 60, 15 * 60)


# One feed is parsed at a time. Downloads overlap (they are mostly waiting), but a parse turns a
# ~1 MB body into ~8 MB of Python objects, and four at once was the largest single term in the
# 96 MB budget (tracemalloc: 13.7 MB for the four big feeds together, 7.8 MB one at a time).
# A thread that runs a feed opens a ``parse_turn()``; its first finished download takes the gate,
# which it then keeps until the read is stored. Outside a turn (feedcheck, tests) there's no gate.
_parse_gate = threading.Lock()
_turn = threading.local()


class parse_turn:
    """Context for one feed read: at most one thread at a time holds downloaded data in a turn."""

    def __enter__(self):
        _turn.open, _turn.held = True, False
        return self

    def __exit__(self, *exc):
        if getattr(_turn, "held", False):
            _parse_gate.release()
        _turn.open, _turn.held = False, False
        return False


def _take_parse_gate():
    if getattr(_turn, "open", False) and not _turn.held:
        _parse_gate.acquire()
        _turn.held = True


def parse_gate_busy():
    return _parse_gate.locked()


class ProviderError(Exception):
    """A feed couldn't be read or didn't have the expected shape.

    The message never holds a URL, query string, response body or secret:
    only ``<feed>: <reason>``. ``retry_after`` (seconds) is set when the
    server asked us to wait.
    """

    def __init__(self, feed_key, reason, retry_after=None):
        super().__init__(f"{feed_key}: {reason}")
        self.feed = feed_key
        self.reason = reason
        self.retry_after = retry_after


@dataclass(frozen=True)
class Feed:
    """One feed: how often to read it and how old its snapshot may get.

    ``fetch(ctx)`` returns ``{"records": [...], **extra}``. ``ctx`` is a
    :class:`FetchContext` with the corridor bbox and secrets.
    ``stale_s`` is the limit on the snapshot's check time; record-level
    limits (station readings, passes, border lanes) live in ``state``.
    """

    key: str
    provider: str
    label: str
    interval_s: int
    stale_s: int | None
    fetch: object
    needs_key: str | None = None
    corridor: bool = True
    keeps_previous: bool = False       # fetch reads ``ctx.previous``, the last stored snapshot
    # The parser's version, stamped on every snapshot. Raise it when a parser fix means reads made by
    # the old parser are wrong: a stored snapshot with another version counts as never read (so it
    # can't call a section clear) and the feed is read again at once.
    parser: int = 1


@dataclass
class FetchContext:
    bbox: tuple | None = None          # (min_lon, min_lat, max_lon, max_lat), already padded
    secrets: dict = field(default_factory=dict)
    http: "Http" = None
    now: datetime = None
    page_delay: float = 0.0            # seconds between paged requests (the feed check sets 1 s)
    previous: tuple | None = None      # (checked_at, data) of the last stored read, for ``keeps_previous`` feeds
    def __post_init__(self):
        if self.http is None:
            self.http = Http()
        if self.now is None:
            self.now = datetime.now(timezone.utc)


FEEDS: dict[str, Feed] = {}


def feed(key, provider, label, interval_s, stale_s, needs_key=None, corridor=True, keeps_previous=False, parser=1):
    def register(fn):
        FEEDS[key] = Feed(key, provider, label, interval_s, stale_s, fn, needs_key, corridor, keeps_previous, parser)
        return fn
    return register


def parser_version(key):
    """The current parser version of feed ``key`` (1 for keys no longer registered)."""
    f = FEEDS.get(key)
    return f.parser if f else 1


class Http:
    """A small ``requests`` wrapper with the app's rules.

    One request in flight per host, a descriptive User-Agent, bounded
    timeouts and body size, no redirects to other hosts, ``Retry-After``
    honoured, and errors that never carry the URL (it may hold a key).
    """

    _host_locks: dict = {}
    _guard = threading.Lock()

    def __init__(self, session=None):
        if session is None:
            import requests

            session = requests.Session()
        self.session = session
        self.session.headers["User-Agent"] = USER_AGENT

    @classmethod
    def _lock(cls, host):
        with cls._guard:
            return cls._host_locks.setdefault(host, threading.Lock())

    def get(self, feed_key, url, params=None, *, accept="application/json", max_bytes=MAX_FEED_BYTES,
            timeout=READ_TIMEOUT):
        """The body as bytes, or :class:`ProviderError` (status or error class only)."""
        return self.fetch(feed_key, url, params, accept=accept, max_bytes=max_bytes, timeout=timeout)[1]

    def fetch(self, feed_key, url, params=None, *, ok=(200,), accept="application/json",
              max_bytes=MAX_FEED_BYTES, timeout=READ_TIMEOUT):
        """``(status, body)`` for a status in ``ok``; anything else is a :class:`ProviderError`."""
        import requests

        url = with_query(url, params)
        host = urlsplit(url).hostname or ""
        with self._lock(host):
            try:
                resp = self.session.get(url, timeout=(CONNECT_TIMEOUT, timeout),
                                        headers={"Accept": accept}, allow_redirects=False, stream=True)
            except requests.RequestException as exc:
                raise ProviderError(feed_key, type(exc).__name__) from None
            try:
                if resp.status_code in (429, 503):
                    raise ProviderError(feed_key, f"HTTP {resp.status_code}",
                                        retry_after=_retry_after(resp.headers.get("Retry-After")))
                if resp.status_code not in ok:
                    raise ProviderError(feed_key, f"HTTP {resp.status_code}")
                chunks, size = [], 0
                try:
                    for chunk in resp.iter_content(65536):
                        size += len(chunk)
                        if size > max_bytes:
                            raise ProviderError(feed_key, "response too large")
                        chunks.append(chunk)
                except requests.RequestException as exc:
                    raise ProviderError(feed_key, type(exc).__name__) from None
            finally:
                resp.close()
        # Taken after the host lock is let go, so a thread holding the gate can always make its
        # next request (a paged feed) without waiting on a thread that is waiting for the gate.
        _take_parse_gate()
        return resp.status_code, b"".join(chunks)

    def json(self, feed_key, url, params=None, **kw):
        body = self.get(feed_key, url, params, **kw)
        return parse_json(feed_key, body)

    def stream(self, feed_key, url, params=None, *, timeout=30):
        """A raw response for streaming parsers (caller closes it)."""
        import requests

        try:
            resp = self.session.get(with_query(url, params), timeout=(CONNECT_TIMEOUT, timeout),
                                    headers={"Accept": "application/json"}, allow_redirects=False, stream=True)
        except requests.RequestException as exc:
            raise ProviderError(feed_key, type(exc).__name__) from None
        if resp.status_code != 200:
            resp.close()
            raise ProviderError(feed_key, f"HTTP {resp.status_code}",
                                retry_after=_retry_after(resp.headers.get("Retry-After"))
                                if resp.status_code in (429, 503) else None)
        resp.raw.decode_content = True
        return resp


def with_query(url, params):
    """``url`` plus ``params``, keeping commas literal: Open511 rejects ``bbox=a%2Cb%2C...``."""
    if not params:
        return url
    return url + ("&" if "?" in url else "?") + urlencode(params, safe=",")


def parse_json(feed_key, body):
    if isinstance(body, bytes):
        body = body.decode("utf-8-sig", errors="replace")
    stripped = body.lstrip()
    if stripped[:1] == "<":
        raise ProviderError(feed_key, "HTML instead of JSON")
    try:
        return json.loads(body)
    except ValueError:
        raise ProviderError(feed_key, "bad JSON") from None


def _retry_after(value):
    if not value:
        return None
    try:
        return max(1, min(RETRY_AFTER_CAP, int(value)))
    except ValueError:
        return None


def backoff(failures, retry_after=None):
    """Seconds to wait after ``failures`` consecutive failures (1-based)."""
    if retry_after:
        return min(RETRY_AFTER_CAP, retry_after)
    base = BACKOFF[min(failures, len(BACKOFF)) - 1]
    return base + random.uniform(0, 30)


# ── parsing helpers ──

_NUM = re.compile(r"[-−]?\d+(?:\.\d+)?")


def number(value):
    """``-2``, ``"-2"``, ``"0.4 mm"``, ``"9 km/h"`` → float; None for blanks and junk."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = _NUM.search(str(value))
    return float(m.group(0).replace("−", "-")) if m else None


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def parse_iso(value):
    """An ISO time with an offset → aware datetime; None when blank or naive or bad."""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None


_MS_DATE = re.compile(r"/Date\((-?\d+)([+-]\d{4})?\)/")


def ms_date(value):
    """WSDOT ``/Date(1796501203370-0800)/`` → aware UTC datetime (the ms are UTC)."""
    if not isinstance(value, str):
        return None
    m = _MS_DATE.fullmatch(value.strip())
    if not m:
        return None
    return datetime.fromtimestamp(int(m.group(1)) / 1000, timezone.utc)


def f_to_c(value):
    v = number(value)
    return None if v is None else round((v - 32) * 5 / 9, 1)


def in_bbox(lon, lat, bbox):
    if bbox is None:
        return True
    return bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]


def line_in_bbox(pts, bbox):
    """Whether a polyline of ``[lon, lat]`` points touches the bbox, including a
    segment that crosses it with both ends outside (Liang–Barsky clip)."""
    if bbox is None:
        return True
    if any(in_bbox(p[0], p[1], bbox) for p in pts):
        return True
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        dx, dy = x1 - x0, y1 - y0
        t0, t1 = 0.0, 1.0
        for p, q in ((-dx, x0 - bbox[0]), (dx, bbox[2] - x0), (-dy, y0 - bbox[1]), (dy, bbox[3] - y0)):
            if p == 0:
                if q < 0:
                    break
                continue
            t = q / p
            if p < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                break
        else:
            return True
    return False


# A camera id is part of a local URL (``cam/<id>``): only these shapes are ever stored or served,
# so a provider value with "/", dot segments, "?" or "#" can't point the browser anywhere else.
CAM_ID = re.compile(r"(?:drivebc|wsdot|ab511):[A-Za-z0-9_-]{1,40}")


def cam_id(provider, raw):
    """``"drivebc:123"``, or None when the provider's id isn't a plain token."""
    value = f"{provider}:{str(raw).strip()}"
    return value if CAM_ID.fullmatch(value) else None


def synthetic_id(raw):
    """A stable id for a record the feed sent without one (never dropped for lacking it)."""
    import hashlib
    blob = json.dumps(raw, sort_keys=True, default=str).encode()
    return "noid-" + hashlib.sha1(blob).hexdigest()[:12]


def road_key(text):
    """The route number in a road name or ref: ``"Highway 5"``, ``"YH 5"``, ``"I-90"``, ``"090"``,
    ``"SR 26"``, ``"97C"`` → ``"5"``, ``"5"``, ``"90"``, ``"90"``, ``"26"``, ``"97C"``. None if none."""
    if not text:
        return None
    m = re.search(r"(\d+)\s*([A-Z])?\b", str(text).upper())
    if not m:
        return None
    return str(int(m.group(1))) + (m.group(2) or "")


def now_utc():
    return datetime.now(timezone.utc)


def age_s(then, now):
    return None if then is None else (now - then).total_seconds()


def clamp_future(dt, now, slack=timedelta(minutes=15)):
    """A source time more than 15 min in the future is unusable (None)."""
    if dt is None:
        return None
    return None if dt - now > slack else dt


def monotonic():
    return time.monotonic()
