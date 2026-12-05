"""Tesla Superchargers from supercharge.info (static, refreshed daily).

The full list is ~7 MB; it's streamed with ijson and only sites inside the
padded corridor bbox are kept, so memory stays flat.
"""
from __future__ import annotations

from .base import ProviderError, feed, in_bbox, number

URL = "https://supercharge.info/service/supercharge/allSites"
CREDIT = "supercharge.info"
SHOWN = ("OPEN", "CONSTRUCTION", "CLOSED_TEMP")
MIN_SITES = 5000   # the feed has ~11.5k; far fewer means a broken response


@feed("superchargers", "supercharge", "Superchargers", interval_s=24 * 3600, stale_s=None)
def fetch_sites(ctx):
    resp = ctx.http.stream("superchargers", URL, timeout=60)
    try:
        return parse_sites(resp.raw, ctx.bbox)
    finally:
        resp.close()


def parse_sites(stream, bbox):
    import ijson

    out, total = [], 0
    try:
        for site in ijson.items(stream, "item", use_float=True):
            total += 1
            if not isinstance(site, dict):
                continue
            rec = site_record(site)
            if rec and rec["status"] in SHOWN and in_bbox(rec["lon"], rec["lat"], bbox):
                out.append(rec)
    except ijson.JSONError:
        raise ProviderError("superchargers", "bad JSON") from None
    if total < MIN_SITES:
        raise ProviderError("superchargers", f"only {total} sites")
    return {"records": out, "total": total}


def site_record(site):
    gps = site.get("gps") or {}
    lat, lon = number(gps.get("latitude")), number(gps.get("longitude"))
    if lat is None or lon is None or site.get("id") is None:
        return None
    addr = site.get("address") or {}
    return {
        "id": f"sc:{site['id']}",
        "name": str(site.get("name") or "").strip(),
        "city": str(addr.get("city") or "").strip(),
        "lat": lat, "lon": lon,
        "status": str(site.get("status") or "").upper(),
        "stalls": int(site["stallCount"]) if isinstance(site.get("stallCount"), (int, float)) else None,
        "kw": int(site["powerKilowatt"]) if isinstance(site.get("powerKilowatt"), (int, float)) else None,
        "facility": str(site.get("facilityName") or "").strip(),
    }
