"""Geometry on a route line: polyline decoding, chainage and projection.

Pure Python, no Django. Distances in metres, chainage = metres along the
route from its start. Projection uses a local equirectangular frame per
segment, which is exact enough (<0.1%) at these scales.
"""
from __future__ import annotations

import math

R = 6371008.8
CELL = 0.02  # degrees; grid index cell


def decode_polyline(text, precision=5):
    """Google/OSRM encoded polyline → ``[(lat, lon), ...]``."""
    coords, index, lat, lon = [], 0, 0, 0
    factor = 10 ** precision
    while index < len(text):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(text[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lon += delta
        coords.append((lat / factor, lon / factor))
    return coords


def encode_polyline(points, precision=5):
    factor = 10 ** precision
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        ilat, ilon = round(lat * factor), round(lon * factor)
        for d in (ilat - plat, ilon - plon):
            v = ~(d << 1) if d < 0 else d << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        plat, plon = ilat, ilon
    return "".join(out)


def haversine(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(a)))


def bearing(lat1, lon1, lat2, lon2):
    """Initial compass bearing in degrees (0 = north, 90 = east)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def point_in_polygon(lat, lon, ring):
    """``ring`` is ``[[lon, lat], ...]`` (GeoJSON order)."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


class Line:
    """A route polyline with chainage and a grid index for fast projection."""

    def __init__(self, points):
        pts = [(float(a), float(b)) for a, b in points]
        # Drop zero-length repeats (OSRM leg joins).
        self.pts = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
        if len(self.pts) < 2:
            raise ValueError("a route needs at least two distinct points")
        self.ch = [0.0]
        for (a, b), (c, d) in zip(self.pts, self.pts[1:]):
            self.ch.append(self.ch[-1] + haversine(a, b, c, d))
        self.length = self.ch[-1]
        lats = [p[0] for p in self.pts]
        lons = [p[1] for p in self.pts]
        self.bbox = (min(lons), min(lats), max(lons), max(lats))
        self.grid = {}
        for i in range(len(self.pts) - 1):
            (a, b), (c, d) = self.pts[i], self.pts[i + 1]
            for gx in range(int(math.floor(min(b, d) / CELL)), int(math.floor(max(b, d) / CELL)) + 1):
                for gy in range(int(math.floor(min(a, c) / CELL)), int(math.floor(max(a, c) / CELL)) + 1):
                    self.grid.setdefault((gx, gy), []).append(i)

    def padded_bbox(self, metres):
        dlat = metres / 111_000
        dlon = metres / (111_000 * max(0.2, math.cos(math.radians((self.bbox[1] + self.bbox[3]) / 2))))
        return (self.bbox[0] - dlon, self.bbox[1] - dlat, self.bbox[2] + dlon, self.bbox[3] + dlat)

    def _candidates(self, lat, lon, max_d):
        reach_lat = max_d / 111_000
        reach_lon = max_d / (111_000 * max(0.2, math.cos(math.radians(lat))))
        seen = set()
        for gx in range(int(math.floor((lon - reach_lon) / CELL)), int(math.floor((lon + reach_lon) / CELL)) + 1):
            for gy in range(int(math.floor((lat - reach_lat) / CELL)), int(math.floor((lat + reach_lat) / CELL)) + 1):
                for i in self.grid.get((gx, gy), ()):
                    if i not in seen:
                        seen.add(i)
                        yield i

    def project(self, lat, lon, max_d, near=None):
        """``(chainage, distance)`` of the closest point within ``max_d`` metres, or None.

        When the line passes the point more than once, ``near`` (a chainage)
        picks the pass closest to it instead of the closest in space, as long
        as that pass is also within ``max_d``.
        """
        b0, b1, b2, b3 = self.bbox
        pad = max_d / 80_000
        if not (b0 - pad <= lon <= b2 + pad and b1 - pad <= lat <= b3 + pad):
            return None
        kx = math.cos(math.radians(lat)) * math.pi / 180 * R
        ky = math.pi / 180 * R
        hits = []
        for i in self._candidates(lat, lon, max_d):
            (a, b), (c, d) = self.pts[i], self.pts[i + 1]
            ax, ay = (b - lon) * kx, (a - lat) * ky
            bx, by = (d - lon) * kx, (c - lat) * ky
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
            px, py = ax + t * dx, ay + t * dy
            dist = math.hypot(px, py)
            if dist <= max_d:
                hits.append((self.ch[i] + t * (self.ch[i + 1] - self.ch[i]), dist))
        if not hits:
            return None
        if near is not None:
            return min(hits, key=lambda h: (abs(h[0] - near), h[1]))
        return min(hits, key=lambda h: h[1])

    def distance_to(self, lat, lon, max_d):
        hit = self.project(lat, lon, max_d)
        return None if hit is None else hit[1]

    def _index_at(self, chainage):
        lo, hi = 0, len(self.ch) - 1
        while lo < hi - 1:
            mid = (lo + hi) // 2
            if self.ch[mid] <= chainage:
                lo = mid
            else:
                hi = mid
        return lo

    def point_at(self, chainage):
        chainage = max(0.0, min(self.length, chainage))
        i = self._index_at(chainage)
        seg = self.ch[i + 1] - self.ch[i]
        t = 0 if seg == 0 else (chainage - self.ch[i]) / seg
        (a, b), (c, d) = self.pts[i], self.pts[i + 1]
        return (a + t * (c - a), b + t * (d - b))

    def bearing_at(self, chainage, span=300):
        """Travel bearing (forward) around ``chainage``, smoothed over ``span`` metres."""
        a = self.point_at(max(0.0, chainage - span / 2))
        b = self.point_at(min(self.length, chainage + span / 2))
        if a == b:
            i = self._index_at(chainage)
            a, b = self.pts[i], self.pts[i + 1]
        return bearing(a[0], a[1], b[0], b[1])

    def slice(self, start, end, step=None):
        """Points from chainage ``start`` to ``end`` (inclusive ends)."""
        i, j = self._index_at(start), self._index_at(end)
        return [self.point_at(start)] + self.pts[i + 1:j + 1] + [self.point_at(end)]


def densify(coords, spacing=100.0):
    """GeoJSON ``[[lon, lat], ...]`` → ``[(lat, lon), ...]`` with points at most ``spacing`` m apart, and the
    line's length."""
    out, total = [], 0.0
    for (lon1, lat1), (lon2, lat2) in zip(coords, coords[1:]):
        d = haversine(lat1, lon1, lat2, lon2)
        total += d
        n = max(1, int(math.ceil(d / spacing)))
        for k in range(n):
            t = k / n
            out.append((lat1 + t * (lat2 - lat1), lon1 + t * (lon2 - lon1)))
    if coords:
        out.append((coords[-1][1], coords[-1][0]))
    return out, total
