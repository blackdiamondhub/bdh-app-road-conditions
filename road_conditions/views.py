"""Guest views: the trip page, its 60 s fragment and the camera image proxy.

The page never waits on a provider: it renders from the stored snapshots
(stale data shows Unknown, never Open) or "Checking roads…", and asks the
poller for a refresh in the background.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

from bdh_sdk import is_admin
from django.core.handlers.asgi import ASGIRequest
from django.http import Http404, HttpResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_GET

from . import camproxy, present, store, worker
from .providers.base import CAM_ID

NIGHT_FROM, NIGHT_TO = 18, 6
# Pages rendered at once. A render (state, estimate, map and its timed steps, template) peaks at
# about 2 MB of Python objects; 16 at once measured +33 MB, a third of the 96 MB limit. Others wait
# their turn (a render takes well under a second) instead of adding up.
RENDERS = 4
_render_gate = threading.BoundedSemaphore(RENDERS)


def _now():
    return datetime.now(timezone.utc)


def night(fmt, now):
    hour = fmt.local(now).hour
    return hour >= NIGHT_FROM or hour < NIGHT_TO


def _pick(request):
    """``(trip, all_trips, direction)`` from ``?trip=&dir=``; trip None when there are no trips."""
    all_trips = store.trips()
    if not all_trips:
        return None, [], "fwd"
    trip = None
    raw = request.GET.get("trip", "")
    if raw.isdigit():
        trip = next((t for t in all_trips if t.pk == int(raw)), None)
    trip = trip or all_trips[0]
    direction = request.GET.get("dir")
    if direction not in ("fwd", "rev"):
        direction = store.default_direction(trip)
    return trip, all_trips, direction


def _context(request):
    now = _now()
    fmt = store.fmt()
    for _ in range(store.PIN_TRIES):
        trip, all_trips, direction = _pick(request)
        ctx = {"night": night(fmt, now), "compact": request.GET.get("view") == "compact", "trip": trip,
               "clock": fmt.time(now)}
        if trip is None:
            return ctx
        try:
            ctx.update(present.page(trip, all_trips, direction, now, fmt=fmt))
            ctx["admin_line"] = present.admin_line(trip) if is_admin(request) else ""
        except store.TripGone:
            continue  # deleted mid-render: pick again (the first remaining trip)
        return ctx
    raise store.TripGone()


class SentResponse(HttpResponse):
    """A response that lets go of its body once the ASGI server has sent it.

    Django's ASGI handler leaves each finished request in a reference cycle (the cancelled
    disconnect listener's ``RequestAborted`` traceback holds the ``handle`` frame, which holds
    the response) until the cyclic GC next runs, which a quiet process may not do for a long
    time. With large camera stills that measured 30+ dead responses held at once. The handler
    closes the response after the last byte, so ``close()`` drops the body there. The sync test
    client also closes before a test reads ``content``, so only ASGI requests opt in.
    """

    release_on_close = False

    def close(self):
        super().close()
        if self.release_on_close:
            self._container = []


def _sent(request, body, **kwargs):
    resp = SentResponse(body, **kwargs)
    resp.release_on_close = isinstance(request, ASGIRequest)
    return resp


def _page(request, template):
    with _render_gate:
        return _sent(request, render_to_string(template, _context(request), request))


@require_GET
def index(request):
    return _page(request, "road_conditions/page.html")


@require_GET
def fragment(request):
    """The page body only; ``road.js`` swaps it in every 60 s (10 s on a cold start)."""
    resp = _page(request, "road_conditions/_body.html")
    resp["Cache-Control"] = "no-store"
    return resp


@require_GET
def camera(request, cam_id):
    """A matched camera's still, through the proxy (never an open proxy)."""
    if not CAM_ID.fullmatch(cam_id):
        raise Http404("No such camera")
    cam = store.camera(cam_id)
    if cam is None:
        raise Http404("No such camera")
    v = request.GET.get("v", "")
    got = camproxy.image(cam, want=int(v) if v.isdigit() else None)
    if got is None:
        raise Http404("No image")
    body, ctype, when = got
    resp = _sent(request, body, content_type="image/png" if ctype == "image/png" else "image/jpeg")
    resp["X-Image-Time"] = when.isoformat() if when else "unknown"
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "max-age=60"
    resp["Content-Security-Policy"] = "default-src 'none'"
    return resp

