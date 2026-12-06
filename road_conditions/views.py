"""Guest views: the trip page, its 60 s fragment and the camera image proxy.

The page never waits on a provider: it renders from the stored snapshots
(stale data shows Unknown, never Open) or "Checking roads…", and asks the
poller for a refresh in the background.
"""
from __future__ import annotations

from datetime import datetime, timezone

from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from . import camproxy, present, store, worker
from .providers.base import CAM_ID

NIGHT_FROM, NIGHT_TO = 18, 6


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
        except store.TripGone:
            continue  # deleted mid-render: pick again (the first remaining trip)
        return ctx
    raise store.TripGone()


@require_GET
def index(request):
    return render(request, "road_conditions/page.html", _context(request))


@require_GET
def fragment(request):
    """The page body only; ``road.js`` swaps it in every 60 s (10 s on a cold start)."""
    resp = render(request, "road_conditions/_body.html", _context(request))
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
    resp = HttpResponse(body, content_type="image/png" if ctype == "image/png" else "image/jpeg")
    resp["X-Image-Time"] = when.isoformat() if when else "unknown"
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "max-age=60"
    resp["Content-Security-Policy"] = "default-src 'none'"
    return resp

