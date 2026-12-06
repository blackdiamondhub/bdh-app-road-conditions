"""Settings → Road Conditions: trips and the WSDOT access code. Admins only.

Every view checks ``is_admin`` itself (403 otherwise). Changes are POST with
Django CSRF; reads (the page, place search) are GET. Trip edits go through a
route-preview draft bound to the trip's revision, so two admins can't
silently overwrite each other and a failed preview never touches a stored
trip. The WSDOT code is checked with WSDOT before it's stored, and it never
comes back out: not in a page, a response or a log line.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets as pysecrets
from datetime import timedelta

from bdh_sdk import is_admin
from django.db.models import Max
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from . import routing, segments, store
from .geo import haversine
from .models import ProviderCheck, RouteDraft, Trip
from .providers import FEEDS, REGIONS, Http, ProviderError, border, wsdot

log = logging.getLogger(__name__)

NAME_MAX = 60
MAX_TRIPS = 8
DRAFT_TTL = timedelta(minutes=30)
END_REACH = 2000          # m: a crossing this close to an end is that end
SOURCES = (
    ("drivebc", "DriveBC · British Columbia",
     "Roads, cameras, weather stations and summit forecasts. No key needed.", ("drivebc.",)),
    ("wsdot", "WSDOT · Washington",
     "Highway alerts, cameras and mountain passes. Needs a free access code from wsdot.wa.gov/traffic/api.",
     ("wsdot.",)),
    ("border", "Border waits · CBP and CBSA", "Crossings that publish waits. No key needed.", ("border.",)),
    ("superchargers", "Tesla Superchargers · supercharge.info",
     "Sites, stalls and power along each trip. Checked daily; no live stall information.", ("superchargers",)),
)
STALE_MSG = "This trip changed since you opened it. Reload to see the changes."


def _forbidden():
    return HttpResponseForbidden("Admins only.")


def _err(msg, status=400, **extra):
    return JsonResponse({"error": msg, **extra}, status=status)


def _body(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ── the page ──

def _source_rows(fm, have_code):
    checks = list(ProviderCheck.objects.all())
    rows = []
    for key, title, about, prefixes in SOURCES:
        mine = [c for c in checks if c.key.startswith(prefixes) and c.checked_at]
        status = None
        if key == "wsdot" and not have_code:
            status = ("amb", "Not set up. Washington sections show “No data for this section”.")
        elif not mine:
            status = ("dim", "Not checked yet.")
        else:
            bad = sorted((c for c in mine if not c.ok), key=lambda c: c.checked_at, reverse=True)
            if bad:
                label = FEEDS[bad[0].key].label if bad[0].key in FEEDS else title
                status = ("amb", f"Not answering: {label} · tried {fm.time(bad[0].checked_at)}")
            else:
                status = ("okc", f"Working · checked {fm.time(max(c.checked_at for c in mine))}")
        rows.append({"key": key, "title": title, "about": about, "cls": status[0], "status": status[1]})
    return rows


def _trip_line(trip, fm):
    km = fm.dist(trip.route.get("distance") or 0)
    cross = store.crossing(trip.crossing)
    border_txt = f"Border: {cross['name']}" if cross else "No border"
    return f"{trip.origin_label} → {trip.dest_label} · {km} · {border_txt}"


def settings_page(request):
    if not is_admin(request):
        return _forbidden()
    if request.method != "GET":
        return JsonResponse({"error": "GET only"}, status=405)
    fm = store.fmt()
    have_code = bool(store.wsdot_code(refresh=True))
    all_trips = store.trips()
    picked = request.GET.get("trip", "")
    editing = None
    if picked == "new":
        editing = "new"
    elif picked.isdigit():
        editing = next((t for t in all_trips if t.pk == int(picked)), None)
    rows = []
    for t in all_trips:
        needs = store.regions_needing_setup(t)
        rows.append({"id": t.pk, "name": t.name, "shown_first": t.shown_first, "line": _trip_line(t, fm),
                     "no_data": bool(needs), "needs": needs, "sel": editing is t})
    ctx = {
        "active": store.APP_ID, "trips": rows, "editing": editing, "fm": fm,
        "can_add": len(all_trips) < MAX_TRIPS, "only_one": len(all_trips) <= 1,
        "crossings": border.crossings(), "sources": _source_rows(fm, have_code), "have_code": have_code,
        "name_max": NAME_MAX,
    }
    if editing not in (None, "new"):
        ctx["trip"] = editing
        ctx["preview"] = _preview_view(editing.route, editing.sections, fm, have_code)
        ctx["trip_json"] = {"id": editing.pk, "revision": editing.revision, "name": editing.name,
                            "origin": {"label": editing.origin_label, "lat": editing.origin_lat,
                                       "lon": editing.origin_lon},
                            "dest": {"label": editing.dest_label, "lat": editing.dest_lat, "lon": editing.dest_lon},
                            "crossing": editing.crossing, "shown_first": editing.shown_first}
    return render(request, "road_conditions/settings.html", ctx)


def _roads(sections):
    out = []
    for s in sections:
        if s["label"] not in out:
            out.append(s["label"])
    if len(out) > 1:
        return ", ".join(out[:-1]) + " and " + out[-1]
    return out[0] if out else ""


def _preview_view(route, sections, fm, have_code):
    secs = []
    for s in sections:
        cfg = REGIONS.get(s.get("region"))
        ok = bool(cfg) and (not cfg.get("needs_key") or have_code)
        what = f"{s['from']} → {s['to']}"
        if s.get("pass"):
            what += f" · {s['pass']['name']}"
        secs.append({"road": s["label"], "what": what, "dist": fm.dist(s["end"] - s["start"]),
                     "provider": cfg["provider"] if ok else "No data", "no_data": not ok})
    n = len(secs)
    summary = f"{fm.dist(route.get('distance') or 0)} via {_roads(sections)} · {n} section{'s' if n != 1 else ''}"
    missing = [s for s in secs if s["no_data"]]
    note = None
    if missing and not have_code and any(s.get("region") == "WA" for s in sections):
        note = ("No road data for the Washington sections yet: they need a WSDOT access code (Data sources, "
                "below). Superchargers still show.")
        if len(missing) == n:
            note = note.replace("the Washington sections", "any section of this trip")
    elif missing:
        note = "Some sections are outside the areas this app covers and show “No data for this section”."
    return {"summary": summary, "sections": secs, "note": note}


# ── place search ──

@require_GET
def search(request):
    if not is_admin(request):
        return _forbidden()
    try:
        places = routing.search(request.GET.get("q", ""))
    except routing.Busy as exc:
        return _err(str(exc), 429)
    except ProviderError:
        return _err("Place search didn't answer. Try again.", 502)
    return JsonResponse({"places": places})


# ── route preview and save ──

def _place(value):
    if not isinstance(value, dict):
        return None
    label = " ".join(str(value.get("label") or "").split())[:80]
    try:
        lat, lon = float(value.get("lat")), float(value.get("lon"))
    except (TypeError, ValueError):
        return None
    if not label or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {"label": label, "lat": round(lat, 5), "lon": round(lon, 5)}


def _inputs(data):
    """Validated trip inputs from a request body, or an error message."""
    origin, dest = _place(data.get("origin")), _place(data.get("dest"))
    if not origin or not dest:
        return None, "Pick both places from the list."
    if haversine(origin["lat"], origin["lon"], dest["lat"], dest["lon"]) < 1000:
        return None, "From and To are the same place."
    crossing = str(data.get("crossing") or "")
    if crossing and not store.crossing(crossing):
        return None, "Pick a crossing from the list."
    return {"origin": origin, "dest": dest, "crossing": crossing}, None


def _hash(inputs):
    key = [inputs["origin"]["lat"], inputs["origin"]["lon"], inputs["dest"]["lat"], inputs["dest"]["lon"],
           inputs["crossing"]]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def _build(inputs):
    """``(route, sections)`` for the inputs, or raises ``ValueError(message)`` / ``routing.Busy``."""
    o, d = inputs["origin"], inputs["dest"]
    cross = store.crossing(inputs["crossing"])
    points = [(o["lat"], o["lon"]), (d["lat"], d["lon"])]
    near_o = near_d = False
    if cross:
        near_o = haversine(o["lat"], o["lon"], cross["lat"], cross["lon"]) < END_REACH
        near_d = haversine(d["lat"], d["lon"], cross["lat"], cross["lon"]) < END_REACH
        if not (near_o or near_d):
            # Beta: the wait is picked from the trip's ends (CBP into the US, CBSA into Canada), so a
            # crossing part-way along a trip could announce the wrong one. Mid-route crossings come later.
            raise ValueError(f"A border crossing has to be the start or end of the trip. Make "
                             f"{cross['short']} the start or end, or pick None.")
    fail = f"Couldn't find a route from {o['label']} to {d['label']}."
    try:
        route = segments.route_from_osrm(routing.route(points))
    except ProviderError:
        raise ValueError(fail) from None
    except (KeyError, TypeError, ValueError, IndexError):
        raise ValueError(fail) from None
    try:
        sections = segments.build_sections(route, o["label"], d["label"], cross)
    except ValueError:
        raise ValueError(f"The route doesn't go through the {cross['short']} crossing. "
                         "Pick another crossing or None.") from None
    if not sections:
        raise ValueError(fail)
    if cross:
        route["crossing_at_end"] = not near_o
        if not (near_o or near_d):
            route["crossing_mid"] = True
    return route, sections


@require_POST
def preview(request):
    if not is_admin(request):
        return _forbidden()
    data = _body(request)
    trip_id = _int(data.get("trip_id"))
    base = _int(data.get("revision")) or 0
    if trip_id is not None:
        trip = store.get_trip(trip_id)
        if trip is None or trip.revision != base:
            return _err(STALE_MSG, 409)
    inputs, msg = _inputs(data)
    if msg:
        return _err(msg)
    try:
        route, sections = _build(inputs)
    except routing.Busy as exc:
        return _err(str(exc), 429)
    except ValueError as exc:
        suffix = " The trip still uses its last route." if trip_id is not None else ""
        return _err(str(exc) + suffix)
    now = store.now_utc()
    RouteDraft.objects.filter(created_at__lt=now - DRAFT_TTL).delete()
    token = pysecrets.token_hex(16)
    RouteDraft.objects.create(token=token, trip_id=trip_id, base_revision=base, inputs_hash=_hash(inputs),
                              inputs=inputs, route=route, sections=sections, created_at=now)
    fm = store.fmt()
    return JsonResponse({"token": token, **_preview_view(route, sections, fm, bool(store.wsdot_code()))})


@require_POST
def save(request):
    """Save a trip: from a preview draft (``token``), or name/shown-first only for an existing trip."""
    if not is_admin(request):
        return _forbidden()
    data = _body(request)
    name = " ".join(str(data.get("name") or "").split())
    if not name:
        return _err("Give the trip a name.")
    if len(name) > NAME_MAX:
        return _err(f"Keep the name to {NAME_MAX} characters.")
    shown_first = bool(data.get("shown_first"))
    trip_id = _int(data.get("trip_id"))
    base = _int(data.get("revision")) or 0
    token = str(data.get("token") or "")
    fields = {"name": name}
    if token:
        draft = RouteDraft.objects.filter(token=token).first()
        if draft is None or store.now_utc() - draft.created_at > DRAFT_TTL:
            return _err("The route preview expired. Change a place to build it again.")
        if draft.trip_id != trip_id or (trip_id is not None and draft.base_revision != base):
            return _err(STALE_MSG, 409)
        inputs = draft.inputs
        fields.update(origin_label=inputs["origin"]["label"], origin_lat=inputs["origin"]["lat"],
                      origin_lon=inputs["origin"]["lon"], dest_label=inputs["dest"]["label"],
                      dest_lat=inputs["dest"]["lat"], dest_lon=inputs["dest"]["lon"],
                      crossing=inputs["crossing"], route=draft.route, sections=draft.sections,
                      route_source="osrm", built_at=draft.created_at)
    elif trip_id is None:
        return _err("Pick both places from the list.")
    if trip_id is None:
        fields["position"] = (Trip.objects.aggregate(m=Max("position"))["m"] or 0) + 1
        fields["shown_first"] = shown_first or not Trip.objects.exists()
    else:
        fields["shown_first"] = shown_first
    try:
        trip = store.commit_trip(trip_id, base, fields, draft_token=token or None,
                                 max_trips=MAX_TRIPS if trip_id is None else None)
    except store.StaleRevision:
        return _err(STALE_MSG, 409)
    except store.DraftUsed:
        return _err("That route preview was already used. Change a place to build it again.", 409)
    except store.TooMany:
        return _err(f"There can be at most {MAX_TRIPS} trips. Remove one first.")
    return JsonResponse({"ok": True, "id": trip.pk, "revision": trip.revision})


@require_POST
def delete(request):
    if not is_admin(request):
        return _forbidden()
    data = _body(request)
    trip_id, base = _int(data.get("trip_id")), _int(data.get("revision"))
    if trip_id is None or base is None:
        return _err("No trip given.")
    try:
        store.delete_trip(trip_id, base)
    except store.StaleRevision:
        return _err(STALE_MSG, 409)
    except store.LastTrip:
        return _err("This is the only trip. Add another before removing it.")
    return JsonResponse({"ok": True})


# ── WSDOT access code ──

@require_POST
def wsdot_code(request):
    if not is_admin(request):
        return _forbidden()
    code = str(_body(request).get("code") or "").strip()
    if not code or len(code) > 100 or any(c.isspace() for c in code):
        return _err("Not saved: that doesn't look like an access code.")
    try:
        accepted = wsdot.validate_code(Http(), code)
    except ProviderError:
        return _err("Not saved: WSDOT didn't answer. Try again.", 502, tone="info")
    if not accepted:
        return _err("Not saved: WSDOT didn't accept this code.")
    from bdh_sdk import secrets

    try:
        secrets.set(store.WSDOT_SECRET, code, app=store.APP_ID)
    except Exception as exc:  # noqa: BLE001 - the message must not carry the code
        log.error("vault write failed (%s)", type(exc).__name__)
        return _err("Not saved: the hub's vault didn't answer. Try again.", 502, tone="info")
    store.forget_secret_cache()
    now = store.now_utc()
    ProviderCheck.objects.update_or_create(key="wsdot.code", defaults={
        "checked_at": now, "ok": True, "error": "", "failures": 0, "next_at": None})
    from . import worker

    worker.refresh_now([k for k, f in FEEDS.items() if f.needs_key])
    return JsonResponse({"ok": True, "status": f"Working · checked {store.fmt().time(now)}"})
