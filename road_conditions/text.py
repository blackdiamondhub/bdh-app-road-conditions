"""Display and spoken text, in hub units and hub time.

Everything a guest reads is built here from structured fields. Agency free
text is never used except in the labelled detail view.
"""
from __future__ import annotations

from datetime import datetime, timezone

from .providers.base import parse_iso

MINUS = "\u2212"
DIR_WORDS = {"N": "northbound", "S": "southbound", "E": "eastbound", "W": "westbound"}
_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
         "sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def number_words(n):
    """0–199 in words ("minus" handled by the caller)."""
    n = int(n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10])
    rest = n - 100
    return "one hundred" + ("" if rest == 0 else " " + number_words(rest))


class Fmt:
    """Formatting for one hub: units and time zone."""

    def __init__(self, imperial=False, tz=timezone.utc):
        self.imperial = bool(imperial)
        self.tz = tz

    # ── numbers ──
    def dist(self, metres, short=False):
        if metres is None:
            return ""
        if self.imperial:
            v = metres / 1609.344
            unit = "mi"
        else:
            v = metres / 1000
            unit = "km"
        if v < 1:
            return f"under 1 {unit}"
        return f"{round(v)} {unit}"

    def temp_value(self, c):
        if c is None:
            return None
        return round(c * 9 / 5 + 32) if self.imperial else round(c)

    def temp(self, c, unit=True):
        v = self.temp_value(c)
        if v is None:
            return "–"
        text = (MINUS + str(-v)) if v < 0 else str(v)
        return text + ("°F" if self.imperial and unit else "°C" if unit else "°")

    def temp_spoken(self, c):
        v = self.temp_value(c)
        if v is None:
            return None
        words = ("minus " if v < 0 else "") + number_words(abs(v))
        return words + (" degree" if abs(v) == 1 and v >= 0 else " degrees")

    def elev(self, metres):
        if metres is None:
            return ""
        if self.imperial:
            return f"{round(metres * 3.28084):,} ft"
        return f"{round(metres):,} m"

    # ── times ──
    def local(self, dt):
        if isinstance(dt, str):
            dt = parse_iso(dt)
        return dt.astimezone(self.tz) if dt else None

    def time(self, dt):
        d = self.local(dt)
        if d is None:
            return ""
        return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"

    def time_spoken(self, dt):
        d = self.local(dt)
        if d is None:
            return ""
        h = d.hour % 12 or 12
        return f"{h} {'AM' if d.hour < 12 else 'PM'}" if d.minute == 0 else f"{h}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"

    def day_time(self, dt, now):
        """"3:00 PM" today, else "Mon 7:00 AM"."""
        d, n = self.local(dt), self.local(now)
        if d is None:
            return ""
        if d.date() == n.date():
            return self.time(d)
        return f"{d.strftime('%a')} {self.time(d)}"

    def zone_short(self, now=None):
        """The zone for the banner time: "UTC-7" when the abbreviation is ambiguous, else "PST"."""
        note = self.zone_note(now)[len("Times are "):].rstrip(".")
        return note.split(" (")[0]

    def zone_note(self, now=None):
        """Footer note: "Times are UTC-7." when the zone's abbreviation is ambiguous, else "Times are PST (UTC-8).\""""
        d = (now or datetime.now(timezone.utc)).astimezone(self.tz)
        off = d.utcoffset()
        mins = int(off.total_seconds() // 60) if off is not None else 0
        sign = "-" if mins < 0 else "+"
        h, m = divmod(abs(mins), 60)
        utc = f"UTC{sign}{h}" + (f":{m:02d}" if m else "")
        abbr = d.tzname() or ""
        key = getattr(self.tz, "key", "")
        ambiguous = (not abbr or abbr[0] in "+-" or abbr.startswith("UTC")
                     or (abbr == "MST" and key in ("America/Vancouver", "America/Phoenix")))
        if mins == 0 and not key:
            return "Times are UTC."
        return f"Times are {utc}." if ambiguous else f"Times are {abbr} ({utc})."


def duration(minutes):
    """"3 h 30 min", "45 min", "4 h" (minutes already rounded by the caller)."""
    m = int(round(minutes))
    h, m = divmod(max(m, 0), 60)
    if not h:
        return f"{m} min"
    return f"{h} h" if not m else f"{h} h {m} min"


def duration_spoken(minutes):
    """"three hours and thirty minutes", "one hour", "forty-five minutes"."""
    m = int(round(minutes))
    h, m = divmod(max(m, 0), 60)
    hp = f"{number_words(h)} hour{'s' if h != 1 else ''}" if h else ""
    mp = f"{number_words(m)} minute{'s' if m != 1 else ''}" if m or not h else ""
    return " and ".join(p for p in (hp, mp) if p)


def where(section):
    return section.get("where") or section.get("label") or "the road"


GENERIC_STATION = "Weather station"


def station_label(name, capital=True):
    """A weather station's label: "Lake Louise weather station" when it is named after a town within
    ``towns.NEAR`` (or by its agency), "Weather station near Canmore" further out (its name is then
    "near Canmore"), plain "Weather station" with no name. Never starts with a lowercase "near".
    ``capital=False`` for mid-sentence use ("The weather station near Canmore hasn't …")."""
    name = (name or "").strip()
    if name and name != GENERIC_STATION and not name.startswith("near "):
        return f"{name} weather station"
    out = "weather station " + name if name.startswith("near ") else "weather station"
    return out[0].upper() + out[1:] if capital else out


def ends(section, direction):
    """(from, to) labels in the travel direction."""
    return (section["from"], section["to"]) if direction == "fwd" else (section["to"], section["from"])


def place_phrase(rng, sec, direction, fmt, line_event):
    """Where an event is on section ``sec``, in the travel direction, using our own section names.

    ``rng`` is clipped to the section first, so a long event reads correctly
    in every row it touches. Lines: "for 45 km from Merritt", "for 12 km,
    20 km past Merritt" or "for 3 km, 4 km before Hope". Points: "at
    Merritt", "20 km past Merritt" or "4 km before Hope".
    """
    lo, hi = max(rng[0], sec["start"]), min(rng[1], sec["end"])
    if hi < lo:
        lo = hi = min(max(rng[0], sec["start"]), sec["end"])
    a, b = (sec["from"], sec["to"]) if direction == "fwd" else (sec["to"], sec["from"])
    c_near, c_far = (lo, hi) if direction == "fwd" else (hi, lo)
    d_start = abs(c_near - (sec["start"] if direction == "fwd" else sec["end"]))
    d_end = abs((sec["end"] if direction == "fwd" else sec["start"]) - c_far)
    length = hi - lo
    if line_event and length >= 1000:
        if d_start < 1500:
            return f"for {fmt.dist(length)} from {a}"
        if d_end < 1500:
            return f"for {fmt.dist(length)} to {b}"
        if d_end < d_start:
            return f"for {fmt.dist(length)}, starting {fmt.dist(d_end)} before {b}"
        return f"for {fmt.dist(length)}, starting {fmt.dist(d_start)} past {a}"
    if d_start < 1500:
        return f"at {a}"
    if d_end < 1500:
        return f"at {b}"
    return f"{fmt.dist(d_end)} before {b}" if d_end < d_start else f"{fmt.dist(d_start)} past {a}"


def event_text(ev, sec, direction, fmt, now, next_update=True):
    """The one-line headline for an event row, built from structured fields only.

    ``next_update=False`` leaves out the agency's "Next update" time: that is row housekeeping,
    never banner wording (rule 50)."""
    rng = ev["range"]
    line_event = rng[1] - rng[0] >= 1000
    place = place_phrase(rng, sec, direction, fmt, line_event)
    cause = ev.get("cause") or "Road report"
    if ev.get("closed"):
        way = "both ways" if ev.get("applies") == "both" else DIR_WORDS.get(ev.get("direction"), "this way")
        text = f"Closed {way} {place}: {cause.lower()}"
    elif ev.get("chain") == "all":
        text = f"Chains or traction tires required {place}"
    else:
        text = f"{cause} {place}"
    nxt = parse_iso(ev.get("next_update")) if ev.get("next_update") else None
    if next_update and nxt and nxt > now:
        text += f". Next update {fmt.day_time(nxt, now)}"
    return text


def future_prefix(start, fmt, now):
    return f"From {fmt.day_time(start, now)}: "


SURFACE_ADJ = {"snow": "snowy", "ice": "icy", "slush": "slushy", "frost": "frosty", "water": "wet"}


def surface_word(text):
    return (text or "").strip().rstrip(".").capitalize()


def surface_adj(text):
    """"Snow" → "snowy", "Wet" → "wet": a road surface that reads after "and"."""
    low = (text or "").strip().rstrip(".").lower()
    return SURFACE_ADJ.get(low, low)
