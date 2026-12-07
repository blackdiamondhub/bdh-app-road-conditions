"""Border waits: CBP (into the US) and CBSA (into Canada).

Both are officer-entered and can be hours old. The parsers keep the
source's own "as of" time; ``state`` decides when a wait is too old to show
as current. A closed or empty lane is "no report", never 0 minutes.
"""
from __future__ import annotations

import io
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .base import ProviderError, feed, iso

CBP_URL = "https://bwt.cbp.gov/api/bwtnew"
CBSA_URL = "https://www.cbsa-asfc.gc.ca/bwt-taf/bwt-eng.csv"
CREDIT = "CBP, CBSA"

_ZONES = {"PST": -8, "PDT": -7, "MST": -7, "MDT": -6, "CST": -6, "CDT": -5, "EST": -5, "EDT": -4,
          "AST": -4, "ADT": -3, "NST": -3.5, "NDT": -2.5}


def crossings():
    with open(Path(__file__).resolve().parent.parent / "data" / "crossings.json", encoding="utf-8") as fh:
        return json.load(fh)


def _zone(abbr):
    hours = _ZONES.get((abbr or "").upper())
    return None if hours is None else timezone(timedelta(hours=hours))


# ── CBP ──

@feed("border.cbp", "cbp", "CBP border waits", interval_s=300, stale_s=None, corridor=False, keeps_previous=True)
def fetch_cbp(ctx):
    return parse_cbp(ctx.http.json("border.cbp", CBP_URL), ctx.now, ctx.previous)


# Officers sometimes enter the next hourly slot rather than the current one ("At 2:00 am PST" was
# posted at Sumas by 00:08 PST on 12-07; at 01:14 PST five of the 36 ports that showed a time were
# 45 min to 1 h 50 min ahead of their own clock). Such a time says nothing about when the wait was
# entered, only that it was entered before we read it; times this far ahead are taken as that.
CBP_EARLY = timedelta(hours=3)


_CBP_TIME = re.compile(r"^At\s+(?:(noon|midnight)|(\d{1,2}):(\d{2})\s*([ap]m))\s+([A-Z]{3})$", re.I)


def cbp_time(date_text, update_text, now, ahead=timedelta(minutes=15)):
    """``"12/5/2026"`` (the port's own date) + ``"At 8:00 am PST"`` → aware UTC datetime, or None.

    The date is used exactly as the port gives it. A result more than ``ahead``
    past ``now`` is unreadable (None), never moved to another day, so a bad
    date can't pass as a recent report.
    """
    m = _CBP_TIME.match((update_text or "").strip())
    if not m:
        return None
    try:
        month, day, year = (int(v) for v in str(date_text).split("/"))
    except ValueError:
        return None
    zone = _zone(m.group(5))
    if zone is None:
        return None
    if m.group(1):
        hour, minute = (12, 0) if m.group(1).lower() == "noon" else (0, 0)
    else:
        hour = int(m.group(2)) % 12 + (12 if m.group(4).lower() == "pm" else 0)
        minute = int(m.group(3))
    try:
        dt = datetime(year, month, day, hour, minute, tzinfo=zone).astimezone(timezone.utc)
    except ValueError:
        return None
    if dt - now > ahead:
        return None
    return dt


def cbp_anchor(date_text, update_text, now, record, previous_at):
    """When a CBP entry was made, as far as we can tell: ``(text, anchor)``; anchor None is unknown.

    The answer is fixed when the entry's text first appears and kept, unchanged, on every later poll
    until the text changes, whether or not that poll has a usable wait. A poll with no entry text
    keeps the last entry's answer too. So reaching a stated time, a midnight date roll, an app start
    mid-slot or one incomplete poll never makes an entry look newer.

    ``record`` is the same port's record in the last stored read, taken at ``previous_at``. A new
    entry gets its stated time when that isn't ahead of us. One stated up to ``CBP_EARLY`` ahead was
    entered after the last read, so it is as old as that read; with no earlier read, unknown.
    """
    if record and record.get("anchored") and (not update_text or record.get("update_text") == update_text):
        return record.get("update_text"), record.get("anchor")
    if not update_text:
        return "", None
    stated = cbp_time(date_text, update_text, now, ahead=CBP_EARLY)
    if stated is None:
        return update_text, None
    if stated - now <= timedelta(minutes=15):
        return update_text, iso(stated)
    return update_text, iso(previous_at)


def parse_cbp(body, now, previous=None):
    if not isinstance(body, list):
        raise ProviderError("border.cbp", "not a list")
    wanted = {c["cbp_port"]: c["id"] for c in crossings() if c.get("cbp_port")}
    previous_at, earlier = None, {}
    if previous:
        previous_at = previous[0]
        earlier = {r.get("id"): r for r in (previous[1] or {}).get("records") or [] if isinstance(r, dict)}
    out = []
    for p in body:
        if not isinstance(p, dict) or p.get("port_number") not in wanted:
            continue
        lanes = (p.get("passenger_vehicle_lanes") or {}).get("standard_lanes")
        if not isinstance(lanes, dict):
            raise ProviderError("border.cbp", "port without passenger lanes")
        status = str(lanes.get("operational_status") or "").strip()
        delay = str(lanes.get("delay_minutes") or "").strip()
        minutes = int(delay) if delay.isdigit() and status.lower() in ("no delay", "delay") else None
        if str(p.get("port_status") or "").lower() == "closed":
            status, minutes = "Port closed", None
        rid = f"cbp:{wanted[p['port_number']]}"
        text = str(lanes.get("update_time") or "").strip()
        text, anchor = cbp_anchor(p.get("date"), text, now, earlier.get(rid), previous_at)
        out.append({
            "id": rid,
            "crossing": wanted[p["port_number"]],
            "into": "US",
            "minutes": minutes,
            "status": status,
            "lanes_open": int(lanes["lanes_open"]) if str(lanes.get("lanes_open") or "").isdigit() else None,
            "update_text": text,
            "anchored": True,
            "anchor": anchor,
            "reported_at": anchor if minutes is not None else None,
        })
    return {"records": out}


# ── CBSA ──

@feed("border.cbsa", "cbsa", "CBSA border waits", interval_s=300, stale_s=None, corridor=False)
def fetch_cbsa(ctx):
    body = ctx.http.get("border.cbsa", CBSA_URL, accept="text/csv", max_bytes=512 * 1024)
    return parse_cbsa(body.decode("utf-8-sig", errors="replace"), ctx.now)


_CBSA_TIME = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})\s+([A-Z]{3})$")


def cbsa_time(text, now):
    m = _CBSA_TIME.match((text or "").strip())
    if not m:
        return None
    zone = _zone(m.group(6))
    if zone is None:
        return None
    try:
        dt = datetime(*(int(m.group(i)) for i in range(1, 6)), tzinfo=zone).astimezone(timezone.utc)
    except ValueError:
        return None
    return None if dt - now > timedelta(minutes=15) else dt


def cbsa_minutes(text):
    """``"No Delay"`` → 0; ``"5 minutes"`` → 5; ``"1 hour 10 minutes"`` → 70; ``"--"`` etc. → None."""
    t = (text or "").strip().lower()
    if t == "no delay":
        return 0
    if not t or t in ("--", "not applicable", "closed", "n/a"):
        return None
    hours = re.search(r"(\d+)\s*hours?", t)
    mins = re.search(r"(\d+)\s*min", t)
    if not hours and not mins:
        return None
    return (int(hours.group(1)) * 60 if hours else 0) + (int(mins.group(1)) if mins else 0)


def parse_cbsa(text, now):
    rows = _cbsa_rows(text)
    if not rows or "Customs Office" not in rows[0][0]:
        raise ProviderError("border.cbsa", "unexpected header")
    header = [h.strip() for h in rows[0]]
    try:
        col_time = header.index("Last updated")
        col_flow = header.index("Travellers Flow - Canada bound")
    except ValueError:
        raise ProviderError("border.cbsa", "missing columns") from None
    wanted = {c["cbsa_office"]: c["id"] for c in crossings() if c.get("cbsa_office")}
    out = []
    for row in rows[1:]:
        name = row[0].strip()
        if name not in wanted or len(row) <= col_flow:
            continue
        flow = row[col_flow].strip()
        minutes = cbsa_minutes(flow)
        out.append({
            "id": f"cbsa:{wanted[name]}",
            "crossing": wanted[name],
            "into": "CA",
            "minutes": minutes,
            "status": flow,
            "lanes_open": None,
            "reported_at": iso(cbsa_time(row[col_time], now)) if minutes is not None else None,
        })
    return {"records": out}


def _cbsa_rows(text):
    """Split the ``;;``-separated file. A row may wrap across lines; join until it has every column."""
    records, pending = [], ""
    for line in io.StringIO(text):
        pending += line.rstrip("\r\n")
        cells = pending.split(";;")
        if not records or len(cells) >= len(records[0]):
            records.append([c.strip() for c in cells])
            pending = ""
        else:
            pending += " "
    return records
