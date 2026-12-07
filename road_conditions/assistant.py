"""Assistant tool: ``trip_summary``, a spoken road report for one trip and direction.

The answer is ``{"say", "state"}`` (``voice.spoken``), and the page is shown
on the screen the conversation is at (``show=/?trip=<id>&dir=fwd|rev``).
After an idle stop the snapshots may be old, so this tool (and only this
tool; the page never waits) asks the poller for a fresh read and waits up to
8 s before answering from whatever is there, judged by the freshness rules.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from bdh_sdk import ALL_MODES
from bdh_sdk.tools import Tool, ToolError, ToolResult

from . import store, voice, worker
from .geo import bearing
from .providers import FEEDS, REGIONS

TRIP_SUMMARY = "trip_summary"
WAIT = 8.0
NO_TRIPS = "No trips are set up in Road Conditions."
NO_MATCH = "I couldn't find that trip. The trips are: {names}."
FILLER = {"to", "towards", "toward", "the", "from", "heading", "going", "drive", "driving", "way",
          "direction", "trip", "road", "roads", "a", "of", "on", "bc", "wa"}
HOME = {"home", "back", "return", "returning"}
BORDER_WORDS = {"border", "us", "usa", "states", "america", "canada", "crossing"}
COMPASS = {"north": 0, "northbound": 0, "south": 180, "southbound": 180, "east": 90, "eastbound": 90,
           "west": 270, "westbound": 270}


def tools(mode=None):
    if not store.trips():
        return []
    return [Tool(
        TRIP_SUMMARY, "Road report for a trip",
        "Road conditions for one of the hub's trips (e.g. Sun Peaks to the Sumas border): closures, the "
        "mountain pass, cautions, the border wait and the drive time. Use for 'how are the roads to the border?', "
        "'is the Coquihalla open?', 'what's the border wait?', 'how long to drive to Pullman?'.",
        params={"type": "object", "properties": {
            "trip": {"type": "string", "maxLength": 80,
                     "description": "Which trip, in the guest's words (a place on it). Leave out for the main trip."},
            "direction": {"type": "string", "maxLength": 40,
                          "description": "Which way, in the guest's words: 'to Sun Peaks', 'to the border', "
                                         "'home', 'southbound'. Leave out for the usual direction."},
        }},
        modes=ALL_MODES, readonly=True)]


def words(text):
    return [w for w in re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split() if w]


def find_trip(trips, said):
    """The trip whose name or ends best match ``said``; the first (shown-first) trip when nothing is said."""
    if not trips:
        return None
    wanted = set(words(said)) - FILLER
    if not wanted:
        return trips[0]
    best = None
    for i, t in enumerate(trips):
        names = set(words(" ".join((t.name, t.origin_label, t.dest_label))))
        if t.crossing:
            names |= BORDER_WORDS | {t.crossing}
        score = len(wanted & names)
        if score and (best is None or score > best[0]):
            best = (score, i, t)
    return best[2] if best else None


def find_direction(trip, said, where=None):
    """``"fwd"``/``"rev"`` from free text, else the hub's default for the trip."""
    default = store.default_direction(trip, where)
    said_words = set(words(said))
    if not said_words:
        return default
    if said_words & HOME:
        return "rev" if default == "fwd" else "fwd"   # back towards the end nearer the hub
    said_words = words(said)
    origin, dest = set(words(trip.origin_label)), set(words(trip.dest_label))
    if trip.crossing and not trip.route.get("crossing_mid"):
        if trip.route.get("crossing_at_end", True):
            dest |= BORDER_WORDS | {trip.crossing}
        else:
            origin |= BORDER_WORDS | {trip.crossing}
    # Words after "from" name the start, the rest the destination: "from Sun Peaks" = to the border.
    to_dest = to_origin = 0
    leaving = False
    for w in said_words:
        if w in ("from", "leaving"):
            leaving = True
        elif w in ("to", "towards", "toward"):
            leaving = False
        elif w not in FILLER:
            if w in dest:
                to_dest, to_origin = (to_dest, to_origin + 1) if leaving else (to_dest + 1, to_origin)
            if w in origin:
                to_dest, to_origin = (to_dest + 1, to_origin) if leaving else (to_dest, to_origin + 1)
    if to_dest != to_origin:
        return "fwd" if to_dest > to_origin else "rev"
    for word, deg in COMPASS.items():
        if word in said_words:
            overall = bearing(trip.origin_lat, trip.origin_lon, trip.dest_lat, trip.dest_lon)
            return "fwd" if abs((overall - deg + 180) % 360 - 180) <= 90 else "rev"
    return default


def feeds_for(trip):
    keys = set()
    for s in trip.sections:
        cfg = REGIONS.get(s["region"])
        if cfg:
            keys.update(cfg[k] for k in ("events", "stations", "passes") if cfg.get(k))
    if trip.crossing:
        keys.update(("border.cbp", "border.cbsa"))
    return sorted(keys)


def needs_refresh(trip, meta, now):
    """True when a feed this trip relies on is missing or older than its poll interval."""
    for key in feeds_for(trip):
        m = meta.get(key) or {}
        if not m.get("configured", True):
            continue
        checked = m.get("checked_at")
        if checked is None or (now - checked).total_seconds() > max(FEEDS[key].interval_s, 300):
            return True
    return False


def summary(args, now=None, wait=WAIT):
    trips = store.trips()
    if not trips:
        raise ToolError(NO_TRIPS)
    trip = find_trip(trips, args.get("trip"))
    if trip is None:
        raise ToolError(NO_MATCH.format(names=", ".join(t.name for t in trips)))
    direction = find_direction(trip, args.get("direction"))
    now = now or datetime.now(timezone.utc)
    loaded = store.load_feeds()
    if wait and (needs_refresh(trip, loaded[1], now) or loaded[2]):
        worker.wait_for(feeds_for(trip), wait)
        loaded = store.load_feeds()
        now = max(now, datetime.now(timezone.utc))
    try:
        st = store.trip_state(trip, direction, now, loaded=loaded)
    except store.TripGone:
        raise ToolError(NO_MATCH.format(names=", ".join(t.name for t in store.trips()))) from None
    trip = st["trip"]
    answer = voice.spoken(store.trip_dict(trip), st, store.fmt(), now)
    return ToolResult(answer=answer, show=f"/?trip={trip.pk}&dir={direction}&view=compact")


def run_tool(tool_id, args, mode=None):
    if tool_id != TRIP_SUMMARY:
        raise ToolError(f"Unknown tool {tool_id!r}")
    return summary(args or {})
