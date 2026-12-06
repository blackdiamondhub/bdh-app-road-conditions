"""WSDOT Traveler Information API (Washington): alerts, mountain passes,
cameras and weather stations. Needs an access code (app vault)."""
from __future__ import annotations

import re

from .base import ProviderError, f_to_c, feed, in_bbox, iso, line_in_bbox, ms_date, number, road_key, synthetic_id

PROVIDER = "wsdot"
CREDIT = "WSDOT"
BASE = "https://wsdot.wa.gov/Traffic/api"
ALERTS = BASE + "/HighwayAlerts/HighwayAlertsREST.svc/GetAlertsAsJson"
PASSES = BASE + "/MountainPassConditions/MountainPassConditionsREST.svc/GetMountainPassConditionsAsJson"
CAMERAS = BASE + "/HighwayCameras/HighwayCamerasREST.svc/GetCamerasAsJson"
WEATHER = BASE + "/WeatherInformation/WeatherInformationREST.svc/GetCurrentWeatherInformationAsJson"
IMAGE_HOSTS = ("images.wsdot.wa.gov",)
KEY = "wsdot_access_code"


def _get(ctx, feed_key, url):
    code = ctx.secrets.get(KEY)
    if not code:
        raise ProviderError(feed_key, "not set up")
    body = ctx.http.json(feed_key, url, {"AccessCode": code})
    if not isinstance(body, list):
        raise ProviderError(feed_key, "not a list")
    return body


def validate_code(http, code):
    """True if WSDOT accepts ``code``; False if it refuses; ProviderError if it doesn't answer.

    The code is sent only as the query parameter; nothing here logs or
    returns it.
    """
    try:
        body = http.get("wsdot.check", PASSES, {"AccessCode": code})
    except ProviderError as exc:
        if exc.reason in ("HTTP 400", "HTTP 401", "HTTP 403"):
            return False
        raise ProviderError("wsdot.check", "no answer") from None
    try:
        from .base import parse_json

        data = parse_json("wsdot.check", body)
    except ProviderError:
        return False
    return isinstance(data, list) and len(data) > 0


# ── alerts ──

_DIR = {"N": "N", "S": "S", "E": "E", "W": "W", "B": "B", "I": "I", "D": "D", "BOTH": "B"}


@feed("wsdot.alerts", PROVIDER, "WSDOT alerts", interval_s=300, stale_s=30 * 60, needs_key=KEY)
def fetch_alerts(ctx):
    return parse_alerts(_get(ctx, "wsdot.alerts", ALERTS), ctx.bbox)


def parse_alerts(body, bbox):
    """WSDOT alerts. Like the Open511 parser, nothing is dropped silently: a
    non-object fails the read, a missing AlertID gets a synthetic id, and an
    alert without coordinates is kept unplaced (Unknown if it's on the trip's roads)."""
    out = []
    for a in body:
        if not isinstance(a, dict):
            raise ProviderError("wsdot.alerts", "alert is not an object")
        aid = a.get("AlertID")
        if aid is None or str(aid).strip() == "":
            aid = synthetic_id(a)
        start, end = a.get("StartRoadwayLocation") or {}, a.get("EndRoadwayLocation") or {}
        if not isinstance(start, dict) or not isinstance(end, dict):
            raise ProviderError("wsdot.alerts", "roadway location is not an object")
        pts = []
        for loc in (start, end):
            lat, lon = number(loc.get("Latitude")), number(loc.get("Longitude"))
            if lat and lon and abs(lat) > 1 and abs(lon) > 1:
                pts.append([lon, lat])
        if pts and bbox and not line_in_bbox(pts, bbox):
            continue
        cat = str(a.get("EventCategory") or "")
        prio = str(a.get("Priority") or "")
        head = str(a.get("HeadlineDescription") or "")
        text = _strip_html(head + (" " + a["ExtendedDescription"] if a.get("ExtendedDescription") else ""))
        if len(pts) == 2 and pts[0] != pts[1]:
            geom = {"type": "LineString", "coordinates": pts, "endpoints": True}
        elif pts:
            geom = {"type": "Point", "coordinates": pts[0]}
        else:
            geom = None
        info = cat in ("Road Report", "Pass Report", "Rest Area")
        closed = not info and (cat in ("Closure", "Pass Closure") or bool(_CLOSED_ALL.search(head)))
        out.append({
            "id": f"wsdot:{aid}",
            "provider": PROVIDER,
            "source": "WSDOT",
            "event_type": cat,
            "subtypes": [],
            "severity": "MAJOR" if prio in ("High", "Highest") and not info else "MINOR",
            "closed": closed,
            "roads": [k for k in {road_key(start.get("RoadName")), road_key(end.get("RoadName"))} if k],
            "direction": _DIR.get(str(start.get("Direction") or "B").upper(), "B"),
            "milepost": [number(start.get("MilePost")), number(end.get("MilePost"))],
            "geom": geom,
            "intervals": [[iso(ms_date(a.get("StartTime"))), iso(ms_date(a.get("EndTime")))]],
            "interval_error": False,
            "updated": iso(ms_date(a.get("LastUpdatedTime"))),
            "cause": _cause(cat, head),
            "chain": None,
            "next_update": None,
            "window": None,
            "info_only": info,
            "surface": _surface(head) if cat == "Road Report" else None,
            "text": text[:1200],
        })
    return {"records": out}


_CLOSED_ALL = re.compile(r"\b(is|are|remain[s]?) (fully )?closed\b(?! to (commercial|trucks|oversize))", re.I)


def _strip_html(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()


_CAT_LABELS = {"Collision": "Collision", "Disabled vehicle": "Disabled vehicle", "Debris": "Debris on the road",
               "Construction": "Roadwork", "Road work": "Roadwork", "Maintenance": "Maintenance",
               "Weather advisory": "Weather advisory", "Closure": "Closure", "Pass Closure": "Pass closure",
               "Special Event": "Event", "Road Report": "Road report", "Pass Report": "Pass report",
               "Rest Area": "Rest area", "Incident": "Incident"}


def _cause(cat, head):
    low = head.lower()
    if "overpass" in low and "closed" in low:
        return "Overpass closed"
    if "lane" in low and "clos" in low:
        return "Lane closure"
    return _CAT_LABELS.get(cat, "Road report")


_SURFACES = ("bare and dry", "bare and wet", "wet", "compact snow", "snow and ice", "snow", "ice", "slush")


def _surface(head):
    low = head.lower()
    for s in _SURFACES:
        if s in low:
            return s.capitalize()
    return None


# ── mountain passes ──

@feed("wsdot.passes", PROVIDER, "WSDOT mountain passes", interval_s=600, stale_s=None, needs_key=KEY,
      corridor=False)
def fetch_passes(ctx):
    return parse_passes(_get(ctx, "wsdot.passes", PASSES))


def parse_passes(body):
    out = []
    for p in body:
        if not isinstance(p, dict) or p.get("MountainPassId") is None:
            continue
        updated = ms_date(p.get("DateUpdated"))
        if updated is None:
            raise ProviderError("wsdot.passes", "pass without DateUpdated")
        restrictions = []
        for key in ("RestrictionOne", "RestrictionTwo"):
            r = p.get(key) or {}
            if isinstance(r, dict) and r.get("RestrictionText"):
                restrictions.append({"direction": str(r.get("TravelDirection") or ""),
                                     "text": str(r["RestrictionText"]).strip(),
                                     "level": restriction_level(str(r["RestrictionText"]))})
        cond = str(p.get("RoadCondition") or "").strip()
        out.append({
            "id": f"wsdot:pass:{p['MountainPassId']}",
            "name": str(p.get("MountainPassName") or "").strip(),
            "lat": number(p.get("Latitude")), "lon": number(p.get("Longitude")),
            "elevation_m": round(number(p.get("ElevationInFeet")) * 0.3048) if number(p.get("ElevationInFeet")) else None,
            "air_c": f_to_c(p.get("TemperatureInFahrenheit")),
            "road_condition": cond,
            "road_winter": winter_surface(cond),
            "weather": str(p.get("WeatherCondition") or "").strip(),
            "restrictions": restrictions,
            "reported_at": iso(updated),
        })
    return {"records": out}


_COMMERCIAL = re.compile(r"commercial|over 10,?000|gvw|trucks?\b|oversize", re.I)


def restriction_level(text):
    """``closed``, ``chains`` (chains/traction for all), ``commercial`` (info) or ``none``."""
    low = text.lower()
    if re.search(r"\bclosed\b", low) and "not closed" not in low:
        return "closed"
    if re.search(r"chain|traction", low):
        if _COMMERCIAL.search(low) and "all vehicles" not in low:
            return "commercial"
        return "advised" if "advised" in low and "required" not in low else "chains"
    return "none"


_WINTER = re.compile(r"\b(snow|snowy|slush|slushy|ice|icy|compact(?:ed)?\s+(?:snow|ice))\b", re.I)
_NEGATE = {"no", "not", "without"}


def winter_surface(text):
    """Snow, slush, ice or compact snow on the road, ignoring "no snow or ice" / "free of snow"."""
    if not text:
        return False
    for m in _WINTER.finditer(text):
        clause = re.split(r"[.;,:]", text[:m.start()].lower())[-1]
        before = re.findall(r"[a-z]+", clause)[-4:]
        if any(w in _NEGATE or w == "free" for w in before):
            continue
        return True
    return False


# ── cameras ──

@feed("wsdot.cameras", PROVIDER, "WSDOT cameras", interval_s=3600, stale_s=None, needs_key=KEY)
def fetch_cameras(ctx):
    return parse_cameras(_get(ctx, "wsdot.cameras", CAMERAS), ctx.bbox)


def parse_cameras(body, bbox):
    from urllib.parse import urlsplit

    out = []
    for c in body:
        if not isinstance(c, dict) or c.get("CameraID") is None or not c.get("IsActive", True):
            continue
        loc = c.get("CameraLocation") or {}
        lat, lon = number(loc.get("Latitude")), number(loc.get("Longitude"))
        if not lat or not lon or (bbox and not in_bbox(lon, lat, bbox)):
            continue
        url = str(c.get("ImageURL") or "")
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in IMAGE_HOSTS:
            continue
        road = str(loc.get("RoadName") or "")
        if road in ("Airports", "Ferries"):
            continue
        direction = str(loc.get("Direction") or "").upper()
        out.append({
            "id": f"wsdot:{c['CameraID']}",
            "provider": PROVIDER,
            "name": str(c.get("Title") or "").strip() or f"Camera {c['CameraID']}",
            "caption": "",
            "road": road_key(road),
            "lat": lat, "lon": lon,
            "orientation": {"N": "N", "S": "S", "E": "E", "W": "W"}.get(direction),
            "elevation": None,
            "image_url": url,
            "image_time": None,
            "stale": False,
            "group": f"wsdot:{c['CameraID']}",
            "milepost": number(loc.get("MilePost")),
        })
    return {"records": out}


# ── weather stations ──

@feed("wsdot.weather", PROVIDER, "WSDOT weather stations", interval_s=600, stale_s=None, needs_key=KEY)
def fetch_weather(ctx):
    return parse_weather(_get(ctx, "wsdot.weather", WEATHER), ctx.bbox)


def parse_weather(body, bbox):
    out = []
    for s in body:
        if not isinstance(s, dict) or s.get("StationID") is None:
            continue
        lat, lon = number(s.get("Latitude")), number(s.get("Longitude"))
        if not lat or not lon or (bbox and not in_bbox(lon, lat, bbox)):
            continue
        out.append({
            "id": f"wsdot:{s['StationID']}",
            "provider": PROVIDER,
            "name": str(s.get("StationName") or "").strip(),
            "lat": lat, "lon": lon, "elevation": None,
            "air_c": f_to_c(s.get("TemperatureInFahrenheit")),
            "road_c": None, "surface": None, "snow_cm": None,
            "reported_at": iso(ms_date(s.get("ReadingTime"))),
            "forecast": [],
        })
    return {"records": out}
