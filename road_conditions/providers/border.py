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

@feed("border.cbp", "cbp", "CBP border waits", interval_s=300, stale_s=None, corridor=False)
def fetch_cbp(ctx):
    return parse_cbp(ctx.http.json("border.cbp", CBP_URL), ctx.now)


_CBP_TIME = re.compile(r"^At\s+(?:(noon|midnight)|(\d{1,2}):(\d{2})\s*([ap]m))\s+([A-Z]{3})$", re.I)


def cbp_time(date_text, update_text, now):
    """``"12/5/2026"`` + ``"At 8:00 am PST"`` → aware UTC datetime, or None.

    A time more than 15 min ahead of ``now`` is read as the previous day when
    that puts it within the last 24 h (the feed's date rolls over at
    midnight before the officers' last update does); otherwise None.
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
    if dt - now > timedelta(minutes=15):
        earlier = dt - timedelta(days=1)
        return earlier if timedelta(0) <= now - earlier <= timedelta(hours=24) else None
    return dt


def parse_cbp(body, now):
    if not isinstance(body, list):
        raise ProviderError("border.cbp", "not a list")
    wanted = {c["cbp_port"]: c["id"] for c in crossings() if c.get("cbp_port")}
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
        out.append({
            "id": f"cbp:{wanted[p['port_number']]}",
            "crossing": wanted[p["port_number"]],
            "into": "US",
            "minutes": minutes,
            "status": status,
            "lanes_open": int(lanes["lanes_open"]) if str(lanes.get("lanes_open") or "").isdigit() else None,
            "reported_at": iso(cbp_time(p.get("date"), lanes.get("update_time"), now)) if minutes is not None else None,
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
