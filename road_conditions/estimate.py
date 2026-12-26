"""The drive-time estimate for one trip in one direction: page, voice and map all use this.

Total = calibrated drive time (or the admin's typical time)
      + the border wait for the travel direction, if fresh
      + delays the agencies post with explicit minutes, for current events in my direction.

Nothing else is added. Shown with what it leaves out:

* a closure in my direction → no estimate ("The route is closed");
* a current Travel Not Recommended → no estimate, and that row has no minutes (like a closure);
* a route without step durations → no estimate (Settings offers a rebuild);
* a stale or missing border wait → "Border wait unknown, not included";
* a current caution with no explicit minutes, or "Expect delays" → "Delays possible, not included";
* a covered section with no usable road reports → no estimate ("Some sections have no road
  reports"), one treatment whatever the cause (lead ruling): its provider's key is missing or
  turned down, or its reports (closures) are stale, down or not read yet. A closure could be
  there unseen;
* a section no provider covers at all → the estimate stays, with "Road conditions unknown"
  (nothing will ever report there, so there is nothing to wait for).

Every part is rounded to 5 minutes (a non-zero part is at least 5) and the
total is the sum of the shown parts. Parts that can lapse (border wait, posted
delays) carry ``expires_at``, so the page drops them and re-sums without
re-rounding; ``withhold_at`` is when a known closure in my direction starts.
"""
from __future__ import annotations

import re
from functools import lru_cache

from . import durations as D
from . import text as T
from .providers.base import parse_iso
from .providers.drivebc import starts_later
from .state import EVENTS_STALE, expiry

STEP = 5
COPY_BASIS = "Typical driving, no live traffic"
NOTE_BORDER = "Border wait unknown, not included"
NOTE_DELAYS = "Delays possible, not included"
NOTE_STALE = "Road reports not updating"
NOTE_UNKNOWN = "Road conditions unknown"
WHY_CLOSED = "The route is closed"
WHY_UNTIMED = "No drive time for this route yet"
WHY_CHECKING = "Some sections have no road reports"
WHY_NOT_RECOMMENDED = "Travel not recommended"

# ── posted delays: strict, whole-sentence patterns only (fixture-pinned in tests) ──
_N = r"(\d{1,3})"
_TAIL = r"(?: in (?:each|both) directions?)?"
DELAY_PATTERNS = [
    re.compile(rf"expect {_N}[- ]minutes? delays?", re.I),
    re.compile(rf"expect (?:a )?delays? of (?:up to )?{_N} minutes?{_TAIL}", re.I),
    re.compile(rf"(?:plan ahead and )?expect delays of up to {_N} minutes?{_TAIL}", re.I),
]
HOUR_PATTERN = re.compile(r"expect (?:a |an )?(one|1|two|2)[- ]hours? delays?", re.I)
_HOURS = {"one": 60, "1": 60, "two": 120, "2": 120}
_MENTION = re.compile(r"\bdelays?\b", re.I)
_NEGATED = re.compile(r"\bno (?:\w+ )?(?:other )?delays?\b|\bno delay\b", re.I)
MAX_DELAY_MIN = 180


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|[\r\n]+", text or "") if s.strip()]


def parse_delay(text):
    """``(minutes|None, mentions_delay)`` for an event's text. Minutes only from a sentence that is,
    in full, one of :data:`DELAY_PATTERNS`; the largest such sentence wins."""
    found, mentioned = None, False
    for s in _sentences(text):
        body = s.rstrip(".!? ").strip()
        if _MENTION.search(body) and not _NEGATED.search(body):
            mentioned = True
        minutes = None
        for p in DELAY_PATTERNS:
            m = p.fullmatch(body)
            if m:
                minutes = int(m.group(1))
                break
        else:
            m = HOUR_PATTERN.fullmatch(body)
            if m:
                minutes = _HOURS[m.group(1).lower()]
        if minutes and 0 < minutes <= MAX_DELAY_MIN:
            found = max(found or 0, minutes)
    return found, mentioned


def round_part(minutes):
    if not minutes or minutes <= 0:
        return 0
    return max(STEP, int(STEP * round(minutes / STEP)))


# ── drive time ──

@lru_cache(maxsize=32)
def _section_seconds(trip_id, revision, route_key, state, typical_s, route_json, sections_json):
    import json

    route, sections = json.loads(route_json), json.loads(sections_json)
    parts = D.section_seconds(route, sections)
    return None if parts is None else tuple(D.scaled(parts, typical_s))


def section_seconds(trip, route, sections):
    """Seconds per section (by section index) for this trip, or None if the route isn't timed."""
    import json

    if not D.has_durations(route):
        return None
    pk = trip.get("id") if isinstance(trip, dict) else getattr(trip, "pk", None)
    rev = trip.get("revision") if isinstance(trip, dict) else getattr(trip, "revision", 0)
    key = trip.get("route_key") if isinstance(trip, dict) else getattr(trip, "route_key", "")
    typical = trip.get("typical_drive_s") if isinstance(trip, dict) else getattr(trip, "typical_drive_s", None)
    return _section_seconds(pk, rev, key, D.state(route), typical,
                            json.dumps(route, sort_keys=True), json.dumps(sections, sort_keys=True))


def calibrated_seconds(route, sections):
    parts = D.section_seconds(route, sections)
    return None if parts is None else sum(parts)


# ── the estimate ──

def _event_end(ev, now):
    """When the event's *current* interval ends (latest across DriveBC's two readings), or None
    when it has no known end. A delay is counted only until then."""
    ends = []
    for s, e in list(ev.get("intervals") or []) + list(ev.get("alt_intervals") or []):
        start, end = parse_iso(s) if s else None, parse_iso(e) if e else None
        if (start is None or start <= now) and (end is None or now < end):
            if end is None:
                return None
            ends.append(end)
    return max(ends) if ends else None


def _earliest(*times):
    times = [t for t in times if t is not None]
    return min(times) if times else None


def _not_recommended(row):
    """A current Travel Not Recommended line in my direction on this row."""
    return any(ln.get("not_recommended") and not ln["other"] and not ln.get("stale") and not ln.get("future")
               for ln in row["lines"])


def for_trip(trip, route, sections, ev, now):
    """The estimate for ``ev`` (``state.evaluate`` output) on this trip. Always a dict:

    ``{"ok", "why", "minutes", "parts": [{"kind", "min", "expires_at"?, "label"}],
       "notes": [...], "basis", "rows": {idx: minutes|None},
       "row_delays": {idx: {"min", "expires_at"}}, "withhold_at"}``.
    """
    out = {"ok": False, "why": None, "minutes": None, "parts": [], "notes": [], "basis": COPY_BASIS,
           "rows": {}, "row_delays": {}, "withhold_at": None}
    secs = section_seconds(trip, route, sections)
    if secs is None:
        out["why"] = WHY_UNTIMED
        return out
    closed_rows = {r["idx"] for r in ev["rows"] if r["state"] == "closed" or _not_recommended(r)}
    for sec, s in zip(sections, secs):
        out["rows"][sec["idx"]] = None if sec["idx"] in closed_rows else round_part(s / 60)
    if ev["state"] == "closed":
        out["why"] = WHY_CLOSED
        return out
    # Travel Not Recommended (a current 511 Alberta winter road report) hides the number like a
    # closure does (lead ruling): a drive time would read as advice to go.
    if any(_not_recommended(r) for r in ev["rows"]):
        out["why"] = WHY_NOT_RECOMMENDED
        return out
    # No number while any covered section has no usable road reports: its provider's key is missing
    # or turned down, or its closure evidence isn't current (state.CLOSURE_SOURCES: stale, down or not
    # read yet). A closure could be there unseen, and a closure lost only to its evidence lapsing must
    # not turn back into a drive time. One rule for every cause and source; same function for the
    # first render and every expiry step.
    if any(r.get("no_key") or not r["closure_current"] for r in ev["rows"]):
        out["why"] = WHY_CHECKING
        return out

    drive = round_part(sum(secs) / 60)
    parts = [{"kind": "drive", "min": drive, "label": "driving"}]

    border = ev.get("border")
    if border:
        mine = next((w for w in border["waits"] if w["mine"]), None)
        if mine and mine["fresh"] and mine["minutes"] is not None:
            m = round_part(mine["minutes"])
            if m:
                parts.append({"kind": "border", "min": m, "label": "border wait",
                              "expires_at": mine["expires_at"]})
        else:
            out["notes"].append(NOTE_BORDER)

    seen, possible, withhold = set(), False, []
    for row in ev["rows"]:
        feed_exp = expiry(row.get("as_of"), EVENTS_STALE) if row.get("as_of") else None
        for line in row["lines"]:
            if line["other"] or line.get("stale"):
                continue
            evd = line.get("event")
            if line.get("future"):
                if evd and evd.get("closed"):
                    withhold.append(starts_later(evd, now))
                continue
            if evd is None:
                if line["kind"] == "caution":
                    possible = True
                continue
            if evd["id"] in seen:
                continue
            seen.add(evd["id"])
            minutes, mentioned = parse_delay(evd.get("text") or "")
            if minutes:
                m = round_part(minutes)
                exp = _earliest(_event_end(evd, now), feed_exp)
                parts.append({"kind": "delay", "min": m, "label": "posted delays", "id": evd["id"], "expires_at": exp})
                rd = out["row_delays"].setdefault(row["idx"], {"min": 0, "expires_at": exp})
                rd["min"] += m
                rd["expires_at"] = _earliest(rd["expires_at"], exp)
            elif mentioned or line["kind"] == "caution":
                possible = True
    if possible:
        out["notes"].append(NOTE_DELAYS)
    if ev.get("stale_banner") or any(r["state"] == "stale" or r.get("down") for r in ev["rows"]):
        out["notes"].append(NOTE_STALE)
    elif ev["state"] == "unknown":
        out["notes"].append(NOTE_UNKNOWN)

    out.update(ok=True, parts=_merge_delays(parts), withhold_at=_earliest(*withhold))
    out["minutes"] = sum(p["min"] for p in out["parts"])
    return out


def _merge_delays(parts):
    """One "posted delays" part per expiry time keeps the page's re-sum exact and the text short."""
    keep = [p for p in parts if p["kind"] != "delay"]
    by_exp = {}
    for p in parts:
        if p["kind"] == "delay":
            k = p["expires_at"]
            if k in by_exp:
                by_exp[k]["min"] += p["min"]
                by_exp[k]["ids"].append(p["id"])
            else:
                by_exp[k] = {"kind": "delay", "min": p["min"], "label": "posted delays", "expires_at": k,
                             "ids": [p["id"]]}
    return keep + sorted(by_exp.values(), key=lambda p: (p["expires_at"] is None, p["expires_at"] or 0))


def live(est, now):
    """``est`` as of ``now``: lapsed parts dropped and re-summed (no re-rounding); withheld once a
    known closure has started. The page does the same in JS from the same fields."""
    if not est["ok"]:
        return est
    if est.get("withhold_at") and now >= est["withhold_at"]:
        return dict(est, ok=False, why=WHY_CLOSED, minutes=None, parts=[])
    parts = [p for p in est["parts"] if not p.get("expires_at") or now < p["expires_at"]]
    notes = list(est["notes"])
    if any(p["kind"] == "border" for p in est["parts"]) and not any(p["kind"] == "border" for p in parts):
        notes.append(NOTE_BORDER)
    return dict(est, parts=parts, notes=notes, minutes=sum(p["min"] for p in parts))


# ── words ──

def parts_text(est):
    """"3 h 30 min driving + 15 min border wait"."""
    return " + ".join(f"{T.duration(p['min'])} {p['label']}" for p in est["parts"])


def headline(est):
    return f"About {T.duration(est['minutes'])}" if est["ok"] else "No estimate"


SPOKEN_CLOSED = "There's no drive time until it reopens."
SPOKEN_CHECKING = "There's no drive time because some sections have no road reports."
SPOKEN_NOT_RECOMMENDED = "There's no drive time while travel isn't recommended."
SPOKEN_PART = {"border": "{d} at the border", "delay": "{d} of posted delays"}


def spoken(est, border_said=False):
    """The estimate as the last sentence of ``trip_summary`` (UX order: closures, cautions, pass,
    border, estimate), saying what is and isn't included. ``est`` is ``live(...)`` output.
    "" when the trip isn't timed: no sentence at all then. Whether reports are updating is said by
    the opener, so it isn't repeated here; ``border_said``: a sentence before this one already says
    the wait isn't known."""
    if not est["ok"]:
        return {WHY_CLOSED: SPOKEN_CLOSED, WHY_CHECKING: SPOKEN_CHECKING,
                WHY_NOT_RECOMMENDED: SPOKEN_NOT_RECOMMENDED}.get(est["why"], "")
    s = f"About {T.duration_spoken(est['minutes'])} of driving"
    extra = [p for p in est["parts"] if p["kind"] != "drive"]
    if extra:
        s = f"About {T.duration_spoken(est['minutes'])}, including " + " and ".join(
            SPOKEN_PART[p["kind"]].format(d=T.duration_spoken(p["min"])) for p in extra)
    border, delays = NOTE_BORDER in est["notes"], NOTE_DELAYS in est["notes"]
    if border and delays:
        s += ", not counting the border wait or possible delays"
    elif border:
        s += ", not counting the border wait" + ("" if border_said else ", which isn't known right now")
    elif delays:
        s += ", plus possible delays that aren't timed"
    return s + "."
