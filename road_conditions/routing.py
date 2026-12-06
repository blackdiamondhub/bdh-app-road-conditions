"""Place search and routes for admin-made trips (Settings only).

Photon (komoot) answers place search and the public OSRM demo server builds
routes. Both are free services with usage policies, so:

* only an admin's typing or route preview causes a call, never a guest;
* answers are cached in SQLite (``HttpCache``): searches 30 days, routes 30 days;
* each service has a per-hub budget: Photon 1 call/s and 60 per 10 min,
  OSRM 1 call/s and 20 per hour, shared by every admin on this hub;
* a 429 or 503 backs that service off for 60 s;
* Photon sees only the typed text, OSRM only the chosen coordinates, and the
  User-Agent names the app and its repo.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import deque
from datetime import timedelta

from django.db import IntegrityError

from .models import HttpCache
from .providers.base import Http, ProviderError, now_utc, with_query

PHOTON = "https://photon.komoot.io/api/"
OSRM = "https://router.project-osrm.org/route/v1/driving/"
SEARCH_BBOX = "-140,41,-100,60"          # western Canada and the US northwest, with room
CACHE_TTL = timedelta(days=30)
TIMEOUT = {"photon": 5, "osrm": 10}
# (calls, seconds) windows per service; all must have room for a call.
BUDGET = {"photon": ((1, 1.0), (60, 600.0)), "osrm": ((1, 1.0), (20, 3600.0))}
BACKOFF_S = 60
BUSY = {"photon": "Place search busy. Try again in a minute.",
        "osrm": "Route service busy. Try again in a minute."}

_lock = threading.Lock()
_calls = {k: deque() for k in BUDGET}
_paused_until = {k: 0.0 for k in BUDGET}
_clock = time.monotonic


class Busy(Exception):
    """Over this hub's budget for a service, or it asked us to back off."""

    def __init__(self, service):
        super().__init__(BUSY[service])
        self.service = service


def reset():
    """Forget the budgets (tests)."""
    with _lock:
        for k in BUDGET:
            _calls[k].clear()
            _paused_until[k] = 0.0


def _key(service, url):
    return service + ":" + hashlib.sha256(url.encode()).hexdigest()[:48]


def _cached(service, url):
    hit = HttpCache.objects.filter(key=_key(service, url)).first()
    if hit and now_utc() - hit.created_at < CACHE_TTL:
        return hit.body
    return None


def _store(service, url, body):
    try:
        HttpCache.objects.update_or_create(key=_key(service, url),
                                           defaults={"created_at": now_utc(), "body": body})
    except IntegrityError:
        pass


def _take(service):
    """Reserve one call or raise :class:`Busy`. Never sleeps: the admin sees "busy" instead."""
    now = _clock()
    with _lock:
        if now < _paused_until[service]:
            raise Busy(service)
        calls = _calls[service]
        longest = max(w for _, w in BUDGET[service])
        while calls and now - calls[0] >= longest:
            calls.popleft()
        for limit, window in BUDGET[service]:
            if sum(1 for t in calls if now - t < window) >= limit:
                raise Busy(service)
        calls.append(now)


def _pause(service):
    with _lock:
        _paused_until[service] = _clock() + BACKOFF_S


def _get(service, url, http=None):
    hit = _cached(service, url)
    if hit is not None:
        return hit
    _take(service)
    try:
        body = (http or Http()).json("routing." + service, url, timeout=TIMEOUT[service])
    except ProviderError as exc:
        if exc.reason in ("HTTP 429", "HTTP 503"):
            _pause(service)
            raise Busy(service) from None
        raise
    _store(service, url, body)
    return body


def _detail(p):
    parts = []
    for k in ("county", "state", "country"):
        v = p.get(k)
        if v and v not in parts and v != p.get("name"):
            parts.append(v)
    return ", ".join(parts)


def search(q, http=None):
    """Up to 5 places for ``q``: ``[{label, detail, lat, lon}]``. [] for under 3 characters."""
    q = " ".join((q or "").split())[:80]
    if len(q) < 3:
        return []
    url = with_query(PHOTON, {"q": q, "limit": 5, "lang": "en", "bbox": SEARCH_BBOX})
    body = _get("photon", url, http)
    out, seen = [], set()
    for f in (body or {}).get("features", [])[:5] if isinstance(body, dict) else []:
        p, g = f.get("properties") or {}, f.get("geometry") or {}
        coords = g.get("coordinates") or []
        if len(coords) != 2 or not p.get("name"):
            continue
        item = {"label": str(p["name"])[:80], "detail": _detail(p)[:120],
                "lat": round(float(coords[1]), 5), "lon": round(float(coords[0]), 5)}
        if (item["label"], item["detail"]) in seen:
            continue
        seen.add((item["label"], item["detail"]))
        out.append(item)
    return out


def route_url(points):
    """The OSRM request for a drive through ``points`` (also the key of its cached answer)."""
    coords = ";".join(f"{lon:.5f},{lat:.5f}" for lat, lon in points)
    return with_query(OSRM + coords, {"overview": "full", "steps": "true", "geometries": "polyline6"})


def cached_route(points):
    """The cached OSRM answer for ``points`` (any age; no network), or None."""
    hit = HttpCache.objects.filter(key=_key("osrm", route_url(points))).first()
    return hit.body if hit else None


def route(points, http=None):
    """The OSRM answer for a drive through ``points`` (``[(lat, lon), ...]``)."""
    url = route_url(points)
    body = _get("osrm", url, http)
    if not isinstance(body, dict) or body.get("code") != "Ok" or not body.get("routes"):
        code = body.get("code") if isinstance(body, dict) else "bad answer"
        raise ProviderError("routing.osrm", f"no route ({str(code)[:40]})")
    return body
