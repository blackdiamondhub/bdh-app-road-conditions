"""DriveBC (British Columbia): Open511 events, webcams, weather stations and
high-elevation forecasts.

Data: DriveBC, Open Government Licence – British Columbia. The ``/api/``
endpoints are the DriveBC site's own API, not a published contract, so every
parser checks the shape and fails closed (the last good snapshot stays).
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .base import (ProviderError, cam_id, feed, in_bbox, iso, line_in_bbox, number, parse_iso, parse_json,
                   road_key, synthetic_id)

PROVIDER = "drivebc"
CREDIT = "DriveBC (Open Government Licence – British Columbia)"
OPEN511 = "https://api.open511.gov.bc.ca/events"
WEBCAMS = "https://www.drivebc.ca/api/webcams/"
STATIONS = "https://www.drivebc.ca/api/weather/current/"
HEF = "https://www.drivebc.ca/api/weather/hef/"
IMAGE_HOST = "https://www.drivebc.ca"

PAGE_LIMIT = 500          # Open511's documented maximum; more is an error (code 1005).
MAX_PAGES = 8
FUTURE_SKIP = timedelta(days=7)
# DriveBC's Open511 intervals carry no offset. The Open511 spec says they're in the
# jurisdiction's zone, but every DriveBC event's "Starting 8:00 AM PCT on ..." prose
# matches the interval read as UTC (2026-11-30T15:00 ↔ 8:00 AM UTC-7). This is a
# DriveBC-specific exception to the Open511 contract, so both readings are kept
# (``alt_intervals``) and the event is active under either; see is_active().
# tests/test_providers.py pins the UTC reading against the captured feed.
NAIVE_INTERVAL_ZONE = timezone.utc
BC_ZONE = "America/Vancouver"


# ── Open511 events ──

@feed("drivebc.events", PROVIDER, "DriveBC road reports", interval_s=300, stale_s=30 * 60)
def fetch_events(ctx):
    """Every active BC event, filtered to the corridor here.

    Open511 BC answers any ``bbox=`` query, and any offset at or past the end,
    with the same HTTP 500 / ``error_code`` 1008 (probed 2026-12-05), so neither
    can be used: the app asks for the whole province (~300 events, one page)
    and a page shorter than the limit is the end. Every 500, including 1008
    after a full page, fails the read; the daily feed check confirms the server
    still honours the page limit.
    """
    params = {"format": "json", "status": "ACTIVE", "limit": PAGE_LIMIT}
    pages = []
    offset = 0
    for i in range(MAX_PAGES):
        if i and getattr(ctx, "page_delay", 0):
            time.sleep(ctx.page_delay)
        status, raw = ctx.http.fetch("drivebc.events", OPEN511, {**params, "offset": offset}, ok=(200, 500))
        if status == 500:
            raise ProviderError("drivebc.events", "HTTP 500" + (" (1008)" if _is_1008(raw) else ""))
        events = read_page(parse_json("drivebc.events", raw), offset)
        if not events and not offset:
            raise ProviderError("drivebc.events", "no active events anywhere in BC")
        pages.append(events)
        offset += len(events)
        if len(events) < PAGE_LIMIT:
            return parse_events(pages, ctx.bbox, ctx.now)
    raise ProviderError("drivebc.events", f"no end after {MAX_PAGES} pages")


_PROSE_START = re.compile(r"Starting (\d{1,2}):(\d\d) ([AP]M) (PCT|PDT|PST) on \w+ (\w+) (\d+), (\d{4})")


def prose_start_check(raw_events):
    """``(checked, wrong)``: events whose prose start time disagrees with a UTC reading of the interval.

    Used only to *verify* NAIVE_INTERVAL_ZONE (tests and the daily feed check),
    never to read a schedule.
    """
    checked = wrong = 0
    for e in raw_events:
        m = _PROSE_START.search(e.get("description") or "")
        iv = ((e.get("schedule") or {}).get("intervals") or [])
        if not m or not iv or "/" not in iv[0]:
            continue
        hour = int(m[1]) % 12 + (12 if m[3] == "PM" else 0)
        try:
            local = datetime.strptime(f"{m[5]} {m[6]} {m[7]} {hour}:{m[2]}", "%B %d %Y %H:%M")
            start = datetime.fromisoformat(iv[0].split("/")[0])
        except ValueError:
            continue
        offset = -8 if m[4] == "PST" else -7  # "PCT" is DriveBC's name for BC's permanent UTC-7
        checked += 1
        if start.tzinfo is None and start != local - timedelta(hours=offset):
            wrong += 1
    return checked, wrong


def _is_1008(raw):
    """Open511 BC's generic "Error processing OP5 event data" (bbox queries, offsets past the end)."""
    try:
        body = parse_json("drivebc.events", raw)
    except ProviderError:
        return False
    return isinstance(body, dict) and str(body.get("error_code")) == "1008"


def read_page(body, offset):
    """The events on one page; raises when the page isn't the one we asked for."""
    if not isinstance(body, dict) or not isinstance(body.get("events"), list) \
            or not isinstance(body.get("pagination"), dict):
        raise ProviderError("drivebc.events", "missing events/pagination")
    echoed = body["pagination"].get("offset")
    if str(echoed) != str(offset):
        raise ProviderError("drivebc.events", "offset not echoed")
    if len(body["events"]) > PAGE_LIMIT:
        raise ProviderError("drivebc.events", "page larger than the limit")
    return body["events"]


def parse_events(pages, bbox, now):
    """Normalised events from complete pages. Nothing is dropped silently.

    - A record that isn't an object, or a repeated id, fails the read.
    - A record without an id gets a synthetic one.
    - A record without usable geometry is kept with ``geom`` None; matching
      reports it as *unplaced* when it may be on the trip's roads, which makes
      the banner Unknown.
    - A record on the corridor that is missing a critical field fails the read.
    - A record whose lane state is missing or unrecognised is kept with
      ``state_missing`` (it counts as Caution, never as open road).
    """
    seen, out = set(), []
    for page in pages:
        for raw in page:
            if not isinstance(raw, dict):
                raise ProviderError("drivebc.events", "event is not an object")
            rid = raw.get("id") or synthetic_id(raw)
            if rid in seen:
                raise ProviderError("drivebc.events", "repeated page")
            seen.add(rid)
            ev = open511_event({**raw, "id": rid}, now)
            geom = ev["geom"]
            if geom is not None and bbox and not _geom_in_bbox(geom, bbox):
                continue
            if geom is not None and ev.get("broken"):
                # A record on the corridor we can't read: the whole read fails.
                raise ProviderError("drivebc.events", f"unreadable event on the corridor ({ev['broken']})")
            ev.pop("broken", None)
            out.append(ev)
    return {"records": out}


def _geom_in_bbox(geom, bbox):
    pts = geom["coordinates"] if geom["type"] == "LineString" else [geom["coordinates"]]
    return line_in_bbox(pts, bbox)


# Open511 lane states that aren't a closure. Anything else (or none) is "state_missing".
_LANE_STATES = {"ALL_LANES_OPEN", "SOME_LANES_CLOSED", "SINGLE_LANE_ALTERNATING", "ONE_LANE_OPEN"}

_DIRS = {"N": "N", "S": "S", "E": "E", "W": "W", "BOTH": "B", "NORTHBOUND": "N", "SOUTHBOUND": "S",
         "EASTBOUND": "E", "WESTBOUND": "W"}


def open511_event(raw, now):
    """One Open511 event as an app event dict (``broken`` names a missing critical field)."""
    geom = _geometry(raw.get("geography"))
    broken = None
    roads_raw = raw.get("roads")
    if not isinstance(roads_raw, list) or not roads_raw:
        broken = "roads"
        roads_raw = []
    severity = raw.get("severity")
    if severity not in ("MINOR", "MODERATE", "MAJOR", "UNKNOWN"):
        broken = broken or "severity"
    schedule = raw.get("schedule")
    if not isinstance(schedule, dict):
        broken = broken or "schedule"
        schedule = {}
    roads, directions, closed, state_missing = [], set(), False, False
    for r in roads_raw:
        if not isinstance(r, dict):
            broken = broken or "roads"
            continue
        key = road_key(r.get("name"))
        if key:
            roads.append(key)
        directions.add(_DIRS.get(str(r.get("direction") or "").upper(), "?"))
        lane_state = str(r.get("state") or "").upper()
        if lane_state == "CLOSED":
            closed = True
        elif lane_state not in _LANE_STATES:
            state_missing = True
    direction = directions.pop() if len(directions) == 1 else "B"
    zone, zone_error = NAIVE_INTERVAL_ZONE, False
    if raw.get("timezone"):
        try:
            zone = ZoneInfo(raw["timezone"])
        except Exception:  # noqa: BLE001 - unknown zone: the schedule can't be read; fail safe (active)
            zone_error = True
    intervals, interval_error = parse_intervals(schedule.get("intervals"), zone)
    # The DriveBC exception: offsetless times read as UTC match the prose, but the
    # Open511 contract says the jurisdiction's zone. Keep both readings; the event is
    # active if either reading says so, and "starts later" only if both do.
    alt = []
    if not raw.get("timezone"):
        alt, alt_error = parse_intervals(schedule.get("intervals"), ZoneInfo(BC_ZONE))
        interval_error = interval_error or alt_error
    interval_error = interval_error or zone_error
    desc = str(raw.get("description") or "")
    subtypes = [s for s in (raw.get("event_subtypes") or []) if isinstance(s, str)]
    return {
        "id": "drivebc:" + str(raw["id"]).rsplit("/", 1)[-1],
        "provider": PROVIDER,
        "source": "DriveBC",
        "event_type": str(raw.get("event_type") or ""),
        "subtypes": subtypes,
        "severity": severity if severity in ("MINOR", "MODERATE", "MAJOR") else "UNKNOWN",
        "closed": closed,
        "state_missing": state_missing and not closed,
        "roads": sorted(set(roads)),
        "direction": direction,
        "geom": geom,
        "intervals": intervals,
        "alt_intervals": alt if alt != intervals else [],
        "interval_error": interval_error,
        "updated": iso(parse_iso(raw.get("updated"))),
        "cause": cause_label(raw.get("event_type"), subtypes, desc),
        "chain": chain_rule(desc, subtypes),
        "next_update": iso(next_update(desc)),
        "window": daily_window(desc),
        "text": desc[:1200],
        "broken": broken,
    }


def _geometry(geo):
    if not isinstance(geo, dict):
        return None
    t, c = geo.get("type"), geo.get("coordinates")
    try:
        if t == "Point" and len(c) >= 2:
            return {"type": "Point", "coordinates": [float(c[0]), float(c[1])]}
        if t == "LineString" and len(c) >= 2:
            return {"type": "LineString", "coordinates": [[float(p[0]), float(p[1])] for p in c]}
        if t == "MultiLineString" and c:
            flat = [[float(p[0]), float(p[1])] for line in c for p in line]
            if len(flat) >= 2:
                return {"type": "LineString", "coordinates": flat}
    except (TypeError, ValueError, IndexError):
        return None
    return None


def parse_intervals(values, zone=NAIVE_INTERVAL_ZONE):
    """Open511 ``"start/end"`` strings → ``[[start_iso|None, end_iso|None], ...]`` and an error flag.

    A blank side is open-ended. A time with an offset is used as written; a
    naive one is in ``zone``. Any unreadable interval sets the flag (the event
    then counts as active, failing safe).
    """
    out, error = [], False
    if values is None:
        return out, False
    if not isinstance(values, list):
        return out, True
    for value in values:
        if not isinstance(value, str) or "/" not in value:
            error = True
            continue
        a, b = value.split("/", 1)
        try:
            start = _interval_time(a, zone)
            end = _interval_time(b, zone)
        except ValueError:
            error = True
            continue
        out.append([iso(start), iso(end)])
    return out, error


def _interval_time(text, zone):
    text = text.strip()
    if not text:
        return None
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=zone)


def _holds(intervals, now):
    for start, end in intervals:
        s = parse_iso(start) if start else None
        e = parse_iso(end) if end else None
        if (start and s is None) or (end and e is None):
            return True  # unreadable stored time: fail safe
        if (s is None or s <= now) and (e is None or now < e):
            return True
    return False


def is_active(event, now):
    """Whether ``now`` falls in any interval under any reading (start inclusive,
    end exclusive). For DriveBC's offsetless times the window runs from the
    earliest reading's start to the latest reading's end, so no gap between the
    two readings counts as inactive. No intervals or an unreadable one: active."""
    if event.get("interval_error") or not event.get("intervals"):
        return True
    alt = event.get("alt_intervals") or []
    spans = list(event["intervals"]) + list(alt)
    for (s1, e1), (s2, e2) in zip(event["intervals"], alt):
        spans.append([min(s1, s2, key=_t) if s1 and s2 else None,
                      max(e1, e2, key=_t) if e1 and e2 else None])
    return _holds(spans, now)


def _t(value):
    return parse_iso(value) or datetime.min.replace(tzinfo=timezone.utc)


def starts_later(event, now):
    """The earliest possible start if the event hasn't started under any reading (None otherwise)."""
    if is_active(event, now):
        return None
    starts = [parse_iso(s) for s, _ in (event.get("intervals") or []) + (event.get("alt_intervals") or []) if s]
    future = [s for s in starts if s and s > now]
    return min(future) if future else None


# Fixed allowlist of cause phrases. Anything else becomes a generic label.
_CAUSES = (
    ("slippery sections", "Slippery sections"), ("black ice", "Black ice"), ("compact snow", "Compact snow"),
    ("snow", "Snow on the road"), ("dense fog", "Dense fog"), ("fog patches", "Fog patches"),
    ("limited visibility", "Limited visibility"), ("avalanche control", "Avalanche control"),
    ("rock fall", "Rockfall"), ("rockfall", "Rockfall"), ("flooding", "Flooding"),
    ("vehicle incident", "Vehicle incident"), ("collision", "Collision"), ("vehicle fire", "Vehicle fire"),
    ("disabled vehicle", "Disabled vehicle"), ("debris", "Debris on the road"),
    ("line painting", "Line painting"), ("bridge maintenance", "Bridge maintenance"),
    ("electrical maintenance", "Electrical work"), ("utility work", "Utility work"),
    ("paving", "Paving"), ("road construction", "Road construction"),
    ("road maintenance", "Road maintenance"), ("construction work", "Construction"),
)
_TYPE_LABELS = {"CONSTRUCTION": "Roadwork", "INCIDENT": "Incident", "ROAD_CONDITION": "Road condition report",
                "WEATHER_CONDITION": "Weather", "SPECIAL_EVENT": "Event"}


def cause_label(event_type, subtypes, desc):
    head = desc.lower()[:120]
    for needle, label in _CAUSES:
        if needle in head:
            return label
    return _TYPE_LABELS.get(str(event_type or "").upper(), "Road report")


_COMMERCIAL = re.compile(r"commercial (vehicle )?chain[- ]?up|chain[- ]?up.{0,40}commercial", re.I)
_CHAINS = re.compile(r"chain[- ]?up|chains? required|traction tires? required", re.I)


def chain_rule(desc, subtypes):
    """``"all"`` (chains/traction for every vehicle), ``"commercial"`` or None."""
    if not _CHAINS.search(desc) and not any("CHAIN" in s.upper() for s in subtypes):
        return None
    return "commercial" if _COMMERCIAL.search(desc) else "all"


_MONTHS = {m: i + 1 for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july",
                                           "august", "september", "october", "november", "december"))}
_NEXT = re.compile(r"Next update:\s*([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\s+at\s+"
                   r"(\d{1,2}):(\d{2})\s*([ap]m)\s*(PCT|PST|PDT|MST)?", re.I)


def next_update(desc):
    """DriveBC's "Next update: December 5th, 2026 at 3:00pm PCT" as UTC (None unless it matches exactly)."""
    m = _NEXT.search(desc or "")
    if not m:
        return None
    month = _MONTHS.get(m.group(1).lower())
    if not month:
        return None
    hour = int(m.group(4)) % 12 + (12 if m.group(6).lower() == "pm" else 0)
    zone = {"PST": timezone(timedelta(hours=-8)), "PDT": timezone(timedelta(hours=-7)),
            "MST": timezone(timedelta(hours=-7))}.get((m.group(7) or "").upper(), ZoneInfo(BC_ZONE))
    try:
        return datetime(int(m.group(3)), month, int(m.group(2)), hour, int(m.group(5)), tzinfo=zone)
    except ValueError:
        return None


_WINDOW = re.compile(r"From (\d{1,2}:\d{2} [AP]M) to (\d{1,2}:\d{2} [AP]M)", re.I)


def daily_window(desc):
    """A "From 8:00 PM to 5:00 AM" daily window as text (annotation only; never gates a closure)."""
    m = _WINDOW.search(desc or "")
    return [m.group(1).upper(), m.group(2).upper()] if m else None


# ── webcams ──

@feed("drivebc.webcams", PROVIDER, "DriveBC cameras", interval_s=900, stale_s=None)
def fetch_webcams(ctx):
    return parse_webcams(ctx.http.json("drivebc.webcams", WEBCAMS), ctx.bbox)


def parse_webcams(body, bbox):
    if not isinstance(body, list):
        raise ProviderError("drivebc.webcams", "not a list")
    out, bad = [], 0
    for c in body:
        if not isinstance(c, dict):
            bad += 1
            continue
        loc = (c.get("location") or {}).get("coordinates") if isinstance(c.get("location"), dict) else None
        img = (c.get("links") or {}).get("imageDisplay") if isinstance(c.get("links"), dict) else None
        if c.get("id") is None or not loc or len(loc) < 2:
            bad += 1
            continue
        lon, lat = float(loc[0]), float(loc[1])
        if bbox and not in_bbox(lon, lat, bbox):
            continue
        if not img or not isinstance(img, str) or not img.startswith("/"):
            raise ProviderError("drivebc.webcams", "corridor camera without an image link")
        if c.get("is_on") is False or c.get("should_appear") is False:
            continue
        cid = cam_id("drivebc", c["id"])
        if cid is None:          # not a plain token: never put it in a URL
            bad += 1
            continue
        out.append({
            "id": cid,
            "provider": PROVIDER,
            "name": str(c.get("name") or "").removesuffix(f" - {c.get('orientation')}").strip()
            or f"Camera {c['id']}",
            "caption": str(c.get("caption") or ""),
            "road": road_key(c.get("highway")),
            "lat": lat, "lon": lon,
            "orientation": str(c.get("orientation") or "").upper() or None,
            "elevation": number(c.get("elevation")),
            "image_url": IMAGE_HOST + img.split("?", 1)[0],
            "image_time": iso(parse_iso(c.get("last_update_modified"))),
            "stale": bool(c.get("marked_stale") or c.get("marked_delayed")),
            "group": str(c.get("group") or c["id"]),
            "station": c.get("local_weather_station"),
        })
    if body and bad > len(body) * 0.1:
        raise ProviderError("drivebc.webcams", f"{bad} of {len(body)} cameras unreadable")
    return {"records": out}


# ── weather stations ──

@feed("drivebc.stations", PROVIDER, "DriveBC weather stations", interval_s=300, stale_s=None)
def fetch_stations(ctx):
    return parse_stations(ctx.http.json("drivebc.stations", STATIONS, {"format": "json"}), ctx.bbox)


def parse_stations(body, bbox):
    if not isinstance(body, list):
        raise ProviderError("drivebc.stations", "not a list")
    out = []
    for s in body:
        if not isinstance(s, dict) or s.get("id") is None:
            continue
        loc = (s.get("location") or {}).get("coordinates") if isinstance(s.get("location"), dict) else None
        if not loc or len(loc) < 2:
            continue
        lon, lat = float(loc[0]), float(loc[1])
        if bbox and not in_bbox(lon, lat, bbox):
            continue
        reported = parse_iso(s.get("issuedUtc"))
        if reported is None:
            raise ProviderError("drivebc.stations", "corridor station without issuedUtc")
        out.append({
            "id": f"drivebc:{s['id']}",
            "provider": PROVIDER,
            "name": str(s.get("weather_station_name") or "").strip() or f"Station {s['id']}",
            "lat": lat, "lon": lon,
            "elevation": number(s.get("elevation")),
            "air_c": number(s.get("air_temperature")),
            "road_c": number(s.get("road_temperature")),
            "surface": _surface(s.get("pavement_status")),
            "snow_cm": number(s.get("snow")),
            "reported_at": iso(reported),
            "forecast": [{"label": str(f.get("Period") or ""), "summary": str(f.get("Text") or "")}
                         for f in (s.get("forecast_group") or [])[:2] if isinstance(f, dict)],
        })
    return {"records": out}


def _surface(value):
    text = str(value or "").strip()
    return None if text.lower() in ("", "none", "null", "n/a", "unknown") else text


# ── high-elevation forecasts ──

@feed("drivebc.hef", PROVIDER, "DriveBC mountain forecasts", interval_s=1800, stale_s=None, corridor=False)
def fetch_hef(ctx):
    return parse_hef(ctx.http.json("drivebc.hef", HEF, {"format": "json"}))


def parse_hef(body):
    if not isinstance(body, list):
        raise ProviderError("drivebc.hef", "not a list")
    out = []
    for h in body:
        if not isinstance(h, dict) or not h.get("id"):
            continue
        if not isinstance(h.get("forecasts"), list):
            raise ProviderError("drivebc.hef", "forecasts is not a list")
        loc = (h.get("location") or {}).get("coordinates") if isinstance(h.get("location"), dict) else None
        if not loc:
            continue
        warnings = h.get("warnings")
        if isinstance(warnings, str):
            warnings = [warnings]
        elif isinstance(warnings, list):
            warnings = [w if isinstance(w, str) else str(w.get("text") or w.get("headline") or w)
                        for w in warnings if w]
        else:
            warnings = []
        out.append({
            "id": f"drivebc:{h['id']}",
            "name": str(h.get("name") or ""),
            "hwy": str(h.get("hwyName") or ""),
            "lon": float(loc[0]), "lat": float(loc[1]),
            "issued_at": iso(parse_iso(h.get("issued_utc"))),
            "forecasts": [{"label": str(f.get("label") or ""), "summary": str(f.get("summary") or "")}
                          for f in h["forecasts"][:3] if isinstance(f, dict)],
            "warnings": [w for w in warnings if w],
        })
    return {"records": out}
