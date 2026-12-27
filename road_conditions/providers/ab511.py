"""511 Alberta (Alberta Transportation's traveller API v2): events, winter road
conditions, cameras and weather stations. Needs a free developer key (app vault).

Docs: https://511.alberta.ca/developers/doc. Limit: 10 calls per 60 s per key; the
four feeds here make about one call a minute. Measured against the live API
(2026-12-26): times are Unix seconds, ``EncodedPolyline`` can be ``"None"``, and
weather station temperatures are degrees Celsius (the docs say Fahrenheit, but
readings match Environment Canada's nearby stations in °C to within a few degrees).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from ..geo import decode_polyline
from .base import KEY_REJECTED, ProviderError, cam_id, feed, in_bbox, iso, line_in_bbox, number, parse_json, road_key, synthetic_id

log = logging.getLogger(__name__)

PROVIDER = "ab511"
CREDIT = "511 Alberta"
BASE = "https://511.alberta.ca/api/v2/get/"
EVENTS = BASE + "event"
WINTERROADS = BASE + "winterroads"
CAMERAS = BASE + "cameras"
STATIONS = BASE + "weatherstations"
IMAGE_HOSTS = ("511.alberta.ca",)
IMAGE_PATH = "/map/Cctv/"
KEY = "ab511_key"


def _body(http, feed_key, url, key):
    """The raw body for ``url`` with ``key``. A refused key is ``ProviderError(feed, KEY_REJECTED)``."""
    status, body = http.fetch(feed_key, url, {"key": key, "format": "json"}, ok=(200, 400, 401, 403))
    if status != 200:
        if b"invalid key" in body[:400].lower() or status in (401, 403):
            raise ProviderError(feed_key, KEY_REJECTED)
        raise ProviderError(feed_key, f"HTTP {status}")
    return body


def _get(ctx, feed_key, url):
    key = ctx.secrets.get(KEY)
    if not key:
        raise ProviderError(feed_key, "not set up")
    body = _body(ctx.http, feed_key, url, key)
    data = parse_json(feed_key, body)
    if not isinstance(data, list):
        raise ProviderError(feed_key, "not a list")
    return data


def validate_key(http, key):
    """True if 511 Alberta accepts ``key``; False if it refuses; ProviderError if it doesn't answer.

    Reads the smallest feed (weather stations, ~30 KB). The key goes only into the
    query string; nothing here logs or returns it. A 429 keeps its ``retry_after``.
    """
    try:
        body = _body(http, "ab511.check", STATIONS, key)
    except ProviderError as exc:
        if exc.reason == KEY_REJECTED:
            return False
        if exc.retry_after or exc.reason in ("HTTP 429", "HTTP 503"):
            raise ProviderError("ab511.check", "rate limited", retry_after=exc.retry_after) from None
        raise ProviderError("ab511.check", "no answer") from None
    try:
        data = parse_json("ab511.check", body)
    except ProviderError:
        return False
    return isinstance(data, list) and len(data) > 0


def unix(value):
    """Unix seconds → aware UTC datetime (None for blanks, junk and zero)."""
    v = number(value)
    if not v or v <= 0:
        return None
    try:
        return datetime.fromtimestamp(v, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _poly(text):
    """An encoded polyline → ``[[lon, lat], ...]``, or None for blanks and ``"None"``."""
    if not isinstance(text, str) or text.strip() in ("", "None", "null"):
        return None
    try:
        pts = decode_polyline(text)
    except (ValueError, IndexError):
        return None
    coords = [[lon, lat] for lat, lon in pts if abs(lat) <= 90 and abs(lon) <= 180]
    return coords if len(coords) >= 2 else None


def iter_array(feed_key, body):
    """Each element of a top-level JSON array, decoded one at a time.

    The winter roads body is ~1.5 MB; ``json.loads`` of all of it holds ~4 MB of objects
    at once, most of them outside the corridor. Decoding element by element keeps one
    record alive at a time next to the text.
    """
    if isinstance(body, bytes):
        body = body.decode("utf-8-sig", errors="replace")
    dec = json.JSONDecoder()
    n, i = len(body), 0
    while i < n and body[i].isspace():
        i += 1
    if i >= n or body[i] != "[":
        if body[i:i + 1] == "<":
            raise ProviderError(feed_key, "HTML instead of JSON")
        raise ProviderError(feed_key, "not a list")
    i += 1
    while True:
        while i < n and body[i] in " \t\r\n,":
            i += 1
        if i >= n:
            raise ProviderError(feed_key, "bad JSON")
        if body[i] == "]":
            return
        try:
            obj, i = dec.raw_decode(body, i)
        except ValueError:
            raise ProviderError(feed_key, "bad JSON") from None
        yield obj


# ── events ──

_DIR = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "NORTHBOUND": "N", "SOUTHBOUND": "S",
        "EASTBOUND": "E", "WESTBOUND": "W", "BOTH": "B", "ALL": "B"}

# 511 Alberta's EventType / EventSubType → our cause words (subtype first, case-insensitive).
_SUBTYPES = {
    "landslide": "Landslide", "washout": "Washout", "roadbreakup": "Road breakup", "roughroad": "Rough road",
    "weight restriction": "Weight restriction", "seasonalroadclosure": "Seasonal closure",
    "bridgeconstruction": "Bridge work", "bridgemaintenance": "Bridge work", "bumps": "Bumps",
    "utility work": "Utility work", "power work": "Utility work", "intersection improvements": "Roadwork",
    "constructionwork": "Roadwork", "majorroadconstruction": "Roadwork", "roadreconstruction": "Roadwork",
    "roadmaintenance": "Maintenance", "roadwork": "Roadwork", "wintershutdown": "Roadwork",
    "constructiontrafficmerging": "Roadwork", "roadlayout": "Roadwork",
}
_TYPES = {"roadwork": "Roadwork", "closures": "Closure", "accidentsandincidents": "Incident",
          "generalinfo": "Road report"}


def cause_label(event_type, subtype):
    sub = str(subtype or "").strip().lower()
    if sub in _SUBTYPES:
        return _SUBTYPES[sub]
    return _TYPES.get(str(event_type or "").strip().lower(), "Road report")


@feed("ab511.events", PROVIDER, "511 Alberta events", interval_s=300, stale_s=30 * 60, needs_key=KEY)
def fetch_events(ctx):
    return parse_events(_get(ctx, "ab511.events", EVENTS), ctx.bbox)


def parse_events(body, bbox):
    """Like the other event parsers nothing is dropped silently: a non-object fails the read,
    a missing ID gets a synthetic one, and an event without a usable position is kept unplaced."""
    out = []
    for e in body:
        if not isinstance(e, dict):
            raise ProviderError("ab511.events", "event is not an object")
        eid = e.get("ID")
        if eid is None or str(eid).strip() == "":
            eid = synthetic_id(e)
        line = _poly(e.get("EncodedPolyline"))
        lat, lon = number(e.get("Latitude")), number(e.get("Longitude"))
        lat2, lon2 = number(e.get("LatitudeSecondary")), number(e.get("LongitudeSecondary"))
        if line:
            geom = {"type": "LineString", "coordinates": line}
        elif lat and lon and lat2 and lon2 and (lat, lon) != (lat2, lon2):
            geom = {"type": "LineString", "coordinates": [[lon, lat], [lon2, lat2]], "endpoints": True}
        elif lat and lon:
            geom = {"type": "Point", "coordinates": [lon, lat]}
        else:
            geom = None
        if geom and bbox:
            pts = geom["coordinates"] if geom["type"] == "LineString" else [geom["coordinates"]]
            if not line_in_bbox(pts, bbox):
                continue
        etype = str(e.get("EventType") or "")
        sub = str(e.get("EventSubType") or "")
        closed = e.get("IsFullClosure") is True
        severity = str(e.get("Severity") or "").strip().lower()
        start, end = unix(e.get("StartDate")), unix(e.get("PlannedEndDate"))
        text = " ".join(" ".join(str(e.get(k) or "").split()) for k in ("Description", "Details")).strip()
        roads = road_key(e.get("RoadwayName"))
        out.append({
            "id": f"ab511:{eid}",
            "provider": PROVIDER,
            "source": "511 Alberta",
            "event_type": etype,
            "subtypes": [sub] if sub else [],
            "severity": "MAJOR" if severity == "major" else "MINOR",
            "closed": closed,
            "roads": [roads] if roads else [],
            "direction": _DIR.get(str(e.get("DirectionOfTravel") or "").strip().upper(), "B"),
            "geom": geom,
            "intervals": [[iso(start), iso(end)]] if start or end else [],
            "interval_error": False,
            "updated": iso(unix(e.get("LastUpdated"))),
            "cause": cause_label(etype, sub),
            "chain": None,
            "next_update": None,
            "window": None,
            "text": text[:1200],
        })
    return {"records": out}


# ── winter road conditions ──

# Primary conditions as 511 Alberta abbreviates them → our kinds. Seen 2026-12-26: Bare Dry,
# Bare Wet, Ptly Cvd Snw, Ptly Cvd Ice, Cvd Snw, Cvd Ice, Closed, No Report, Travel Not
# Recommended. The "Snw/Ice" pairs are in the docs' list but weren't seen.
CONDITIONS = {
    "bare dry": "bare_dry", "bare wet": "bare_wet",
    "ptly cvd snw": "partly_snow", "ptly cvd ice": "partly_ice", "ptly cvd snw/ice": "partly_snow_ice",
    "ptly cvd ice/snw": "partly_snow_ice", "partly covered snow": "partly_snow",
    "partly covered ice": "partly_ice", "partly covered snow/ice": "partly_snow_ice",
    "cvd snw": "covered_snow", "cvd ice": "covered_ice", "cvd snw/ice": "covered_snow_ice",
    "cvd ice/snw": "covered_snow_ice", "covered snow": "covered_snow", "covered ice": "covered_ice",
    "covered snow/ice": "covered_snow_ice",
    "travel not recommended": "not_recommended", "closed": "closed", "no report": "no_report",
}
VISIBILITY = {"good": "good", "fair": "fair", "poor": "poor"}


def condition_kind(text):
    """A primary condition's kind; ``"other"`` (logged) for anything not in :data:`CONDITIONS`."""
    low = " ".join(str(text or "").split()).lower()
    kind = CONDITIONS.get(low)
    if kind is None:
        log.info("511 Alberta: unknown winter road condition %r", low[:40])
        return "other"
    return kind


@feed("ab511.winterroads", PROVIDER, "511 Alberta winter roads", interval_s=600, stale_s=None, needs_key=KEY)
def fetch_winterroads(ctx):
    key = ctx.secrets.get(KEY)
    if not key:
        raise ProviderError("ab511.winterroads", "not set up")
    return parse_winterroads(_body(ctx.http, "ab511.winterroads", WINTERROADS, key), ctx.bbox)


def parse_winterroads(body, bbox):
    """``body`` is the raw response (bytes/str) or an already-decoded list (tests)."""
    items = body if isinstance(body, list) else iter_array("ab511.winterroads", body)
    out = []
    for w in items:
        if not isinstance(w, dict):
            raise ProviderError("ab511.winterroads", "report is not an object")
        lines, seen = [], set()
        for text in w.get("EncodedPolyline") or []:
            if text in seen:
                continue
            seen.add(text)
            pts = _poly(text)
            if pts:
                lines.append(pts)
        if not lines:
            continue
        if bbox and not any(line_in_bbox(pts, bbox) for pts in lines):
            continue
        reported = unix(w.get("LastUpdated"))
        if reported is None:
            raise ProviderError("ab511.winterroads", "corridor report without LastUpdated")
        rid = w.get("Id")
        primary = " ".join(str(w.get("Primary Condition") or "").split())
        out.append({
            "id": f"ab511:wr:{rid if rid is not None else synthetic_id(w)}",
            "provider": PROVIDER,
            "lines": lines,
            "roads": [k for k in [road_key(w.get("RoadwayName"))] if k],
            "where": " ".join(str(w.get("LocationDescription") or "").split()),
            "condition": primary,
            "kind": condition_kind(primary),
            "secondary": [" ".join(str(s).split()) for s in (w.get("Secondary Conditions") or [])
                          if isinstance(s, str) and s.strip()],
            "visibility": VISIBILITY.get(str(w.get("Visibility") or "").strip().lower()),
            "reported_at": iso(reported),
        })
    return {"records": out}


# ── cameras ──

_ORIENT = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "NORTHBOUND": "N", "SOUTHBOUND": "S",
           "EASTBOUND": "E", "WESTBOUND": "W"}


@feed("ab511.cameras", PROVIDER, "511 Alberta cameras", interval_s=3600, stale_s=None, needs_key=KEY)
def fetch_cameras(ctx):
    return parse_cameras(_get(ctx, "ab511.cameras", CAMERAS), ctx.bbox)


def parse_cameras(body, bbox):
    """One record per enabled view; a camera's views share its group (one site)."""
    from urllib.parse import urlsplit

    out = []
    for c in body:
        if not isinstance(c, dict) or c.get("Id") is None:
            continue
        lat, lon = number(c.get("Latitude")), number(c.get("Longitude"))
        if not lat or not lon or (bbox and not in_bbox(lon, lat, bbox)):
            continue
        name = " ".join(str(c.get("Location") or "").split())
        road = road_key(c.get("Roadway"))
        for v in c.get("Views") or []:
            if not isinstance(v, dict) or str(v.get("Status") or "").lower() != "enabled":
                continue
            url = str(v.get("Url") or "")
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.hostname not in IMAGE_HOSTS or \
                    not parts.path.startswith(IMAGE_PATH) or parts.query:
                continue
            cid = cam_id(PROVIDER, v.get("Id"))
            if cid is None:          # not a plain token: never put it in a URL
                continue
            out.append({
                "id": cid,
                "provider": PROVIDER,
                "name": name or f"Camera {c['Id']}",
                "caption": "",            # a view's Description is an internal code ("C134")
                "road": road,
                "lat": lat, "lon": lon,
                "orientation": _ORIENT.get(str(c.get("Direction") or "").strip().upper()),
                "elevation": None,
                "image_url": url,
                "image_time": None,
                "stale": False,
                "group": f"ab511:{c['Id']}",
            })
    return {"records": out}


# ── weather stations ──

@feed("ab511.stations", PROVIDER, "511 Alberta weather stations", interval_s=600, stale_s=None, needs_key=KEY)
def fetch_stations(ctx):
    return parse_stations(_get(ctx, "ab511.stations", STATIONS), ctx.bbox)


def station_name(lat, lon):
    """511 Alberta stations have no name: the nearest town ("Lake Louise", "near Canmore")."""
    from ..towns import name_at

    return name_at(lat, lon) or "Weather station"


def _temp_unit(s):
    """``"F"`` when the station says its temperatures are Fahrenheit, else ``"C"``.

    The API sends no unit today and its readings are °C (module docstring), so °C is assumed. Should
    it start naming a temperature unit in one of ``UNIT_FIELDS`` (exact names, any case), that unit
    is honoured. Other fields that merely contain "unit" (a wind speed unit, say) are ignored."""
    for k, v in s.items():
        if str(k).lower() in UNIT_FIELDS and isinstance(v, str):
            word = v.strip().lower().lstrip("°º ")
            if word in ("f", "fahrenheit", "degf", "deg f"):
                return "F"
            if word in ("c", "celsius", "degc", "deg c"):
                return "C"
    return "C"


# The field names a temperature unit may arrive in (compared lower-case).
UNIT_FIELDS = frozenset({"temperatureunit", "temperatureunits", "tempunit", "units", "unit"})


def _celsius(value, unit):
    """Degrees Celsius, converted from Fahrenheit without rounding (the page rounds via fmt.temp)."""
    if value is None or unit != "F":
        return value
    return (value - 32) * 5 / 9


def parse_stations(body, bbox):
    out = []
    for s in body:
        if not isinstance(s, dict) or s.get("Id") is None:
            continue
        lat, lon = number(s.get("Latitude")), number(s.get("Longitude"))
        if not lat or not lon or (bbox and not in_bbox(lon, lat, bbox)):
            continue
        reported = unix(s.get("LastUpdated"))
        if reported is None:
            raise ProviderError("ab511.stations", "corridor station without LastUpdated")
        unit = _temp_unit(s)
        out.append({
            "id": f"ab511:{s['Id']}",
            "provider": PROVIDER,
            "name": station_name(lat, lon),
            "lat": lat, "lon": lon, "elevation": None,
            # Celsius as sent (not the Fahrenheit the docs claim; see the module docstring), unless the
            # station names another unit.
            "air_c": _celsius(number(s.get("AirTemperature")), unit),
            "road_c": _celsius(number(s.get("PavementTemperature")), unit),
            "surface": None, "snow_cm": None,
            "reported_at": iso(reported),
            "forecast": [],
        })
    return {"records": out}
