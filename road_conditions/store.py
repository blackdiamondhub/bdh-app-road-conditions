"""Trips, the corridor revision and feed snapshots in SQLite, plus the page/voice pipeline.

Rules the reviewer asked to be checkable here:

* A refresh reads the corridor revision and bbox together (one row) at fetch
  start and stores both with its snapshot. :func:`save_snapshot` never lets
  an older corridor's result replace a newer one, and :func:`load_feeds`
  ignores a corridor-bound snapshot whose revision isn't current.
* Trip edits go through :func:`commit_trip` / :func:`delete_trip`, which bump
  the trip revision with ``UPDATE … WHERE revision = base`` and the corridor
  revision in the same transaction.
"""
from __future__ import annotations

import json
import logging
import threading
import zlib
from datetime import datetime, timezone
from functools import lru_cache

from django.db import transaction
from django.db.models import F

from . import durations, estimate, match, segments, state, text
from .geo import Line, decode_polyline, haversine
from .models import Corridor, FeedSnapshot, ProviderCheck, RouteDraft, Trip
from .providers import FEEDS, REGIONS, border, key_names, key_refused
from .providers.base import parser_version

log = logging.getLogger(__name__)

APP_ID = "road_conditions"
WSDOT_SECRET = "wsdot_access_code"
CORRIDOR_PAD = 10_000            # metres around every trip's route
SECRET_TTL = 60                  # seconds a "key set up?" answer is reused


class StaleRevision(Exception):
    """The trip changed (or went away) since the editor loaded it."""


def now_utc():
    return datetime.now(timezone.utc)


# ── trips ──

def trips():
    return list(Trip.objects.all())


def get_trip(trip_id):
    return Trip.objects.filter(pk=trip_id).first()


@lru_cache(maxsize=32)
def _line(trip_id, revision, polyline):
    return Line(decode_polyline(polyline))


def line_of(trip):
    return _line(trip.pk, trip.revision, trip.route["polyline"])


def crossing(key):
    if not key:
        return None
    return next((c for c in border.crossings() if c["id"] == key), None)


def _end_name(trip, end, region_other):
    """How a crossing end is spoken: "the US border" leaving Canada, "the Canadian border" leaving the US."""
    label = trip.dest_label if end == "dest" else trip.origin_label
    if not trip.crossing or trip.route.get("crossing_mid") \
            or trip.route.get("crossing_at_end", True) != (end == "dest"):
        return label
    return "the US border" if (REGIONS.get(region_other) or {}).get("country") == "CA" else "the Canadian border"


def trip_dict(trip):
    """The small dict ``state`` and ``voice`` take."""
    secs = trip.sections
    first, last = (secs[0]["region"], secs[-1]["region"]) if secs else (None, None)
    return {
        "id": trip.pk, "name": trip.name,
        "origin": _end_name(trip, "origin", last), "dest": _end_name(trip, "dest", first),
        "origin_label": trip.origin_label, "dest_label": trip.dest_label,
        "crossing": trip.crossing or None, "crossing_at_end": trip.route.get("crossing_at_end", True),
    }


def default_direction(trip, where=None):
    """Away from the trip end nearer the hub (from Sun Peaks: to the border; from Mercer Island: to Sun Peaks)."""
    if where is None:
        from bdh_sdk import location

        try:
            where = location.location()
        except Exception:  # noqa: BLE001
            where = None
    if where is None or not getattr(where, "has_coordinates", False):
        return "fwd"
    to_origin = haversine(where.latitude, where.longitude, trip.origin_lat, trip.origin_lon)
    to_dest = haversine(where.latitude, where.longitude, trip.dest_lat, trip.dest_lon)
    return "rev" if to_dest < to_origin else "fwd"


# ── corridor ──

def _corridor_bbox(lines):
    boxes = [ln.padded_bbox(CORRIDOR_PAD) for ln in lines]
    if not boxes:
        return None
    return [round(min(b[0] for b in boxes), 4), round(min(b[1] for b in boxes), 4),
            round(max(b[2] for b in boxes), 4), round(max(b[3] for b in boxes), 4)]


def corridor():
    """``(rev, bbox)`` from one committed row."""
    row = Corridor.objects.filter(pk=1).values_list("rev", "bbox").first()
    if row is None:
        return 0, None
    return row[0], tuple(row[1]) if row[1] else None


def _bump_corridor():
    """Inside a transaction: recompute the bbox from the stored trips and bump the revision."""
    bbox = _corridor_bbox([line_of(t) for t in Trip.objects.all()])
    updated = Corridor.objects.filter(pk=1).update(rev=F("rev") + 1, bbox=bbox)
    if not updated:
        Corridor.objects.create(pk=1, rev=1, bbox=bbox)


class LastTrip(Exception):
    """Refused: deleting this trip would leave none."""


class TooMany(Exception):
    """Refused: creating this trip would go over the limit."""


class DraftUsed(Exception):
    """The route-preview draft was already used (or expired) by another save."""


def _write_lock():
    """Inside a transaction: take the write lock first (SQLite: RESERVED; Postgres:
    the corridor row), so the checks that follow see every committed edit and no
    other edit can commit between the check and the write."""
    Corridor.objects.filter(pk=1).update(rev=F("rev"))


def commit_trip(trip_id, base_revision, fields, draft_token=None, max_trips=None):
    """Create (``trip_id`` None) or update a trip with its route and sections in one transaction.

    An update only lands when the stored revision still equals
    ``base_revision``; otherwise :class:`StaleRevision` and nothing changes.
    ``draft_token`` is consumed in the same transaction (:class:`DraftUsed` if
    another save got it first); ``max_trips`` is checked under the write lock.
    """
    with transaction.atomic():
        _write_lock()
        if draft_token and RouteDraft.objects.filter(token=draft_token).delete()[0] != 1:
            raise DraftUsed()
        if "route" in fields:
            # A route write (save from a preview, or an explicit rebuild) sets the route's identity
            # and re-arms its one automatic OSRM try, even when the identity is unchanged.
            fields = dict(fields, backfill_key=None, backfill_gen=F("backfill_gen") + 1, route_key=durations.route_key(
                (fields["origin_lat"], fields["origin_lon"]), (fields["dest_lat"], fields["dest_lon"]),
                fields["route"]["polyline"]))
        if "sections" in fields:
            fields = dict(fields, sections_key=segments.sections_key())
        if trip_id is None:
            if max_trips is not None and Trip.objects.count() >= max_trips:
                raise TooMany()
            trip = Trip.objects.create(revision=1, **{k: v for k, v in fields.items() if k != "backfill_gen"})
        else:
            n = Trip.objects.filter(pk=trip_id, revision=base_revision).update(
                revision=F("revision") + 1, **fields)
            if n != 1:
                raise StaleRevision()
            trip = Trip.objects.get(pk=trip_id)
        if fields.get("shown_first"):
            Trip.objects.exclude(pk=trip.pk).filter(shown_first=True).update(
                shown_first=False, revision=F("revision") + 1)
        _bump_corridor()
    _changed()
    return trip


def delete_trip(trip_id, base_revision):
    """Delete a trip unless it's the last one, decided under the write lock."""
    with transaction.atomic():
        _write_lock()
        n, _ = Trip.objects.filter(pk=trip_id, revision=base_revision).delete()
        if n != 1:
            raise StaleRevision()
        if not Trip.objects.exists():
            raise LastTrip()  # rolls the delete back
        if not Trip.objects.filter(shown_first=True).exists():
            first = Trip.objects.order_by("position", "id").first()
            if first:
                Trip.objects.filter(pk=first.pk).update(shown_first=True, revision=F("revision") + 1)
        _bump_corridor()
    _changed()


def reorder(ids_with_revisions):
    """``[(id, revision), ...]`` in the new order; any stale revision refuses the whole move."""
    with transaction.atomic():
        for pos, (tid, rev) in enumerate(ids_with_revisions):
            if Trip.objects.filter(pk=tid, revision=rev).update(position=pos, revision=F("revision") + 1) != 1:
                raise StaleRevision()
    _changed()


# ── drive-time backfill: one automatic OSRM try per route identity ──

def rearm_backfill(trip_id, base_revision):
    """An admin asked for a rebuild that couldn't reach OSRM: give the worker one more try for this
    route. Guarded by the revision (a stale page changes nothing); doesn't bump it."""
    with transaction.atomic():
        trip = Trip.objects.filter(pk=trip_id, revision=base_revision).first()
        if trip is None:
            return False
        route = trip.route
        if durations.state(route) != durations.OK:
            route = dict(route, durations=durations.PENDING)
        # A new generation: a try still in flight from before this re-arm can't store its result.
        n = Trip.objects.filter(pk=trip_id, revision=base_revision).update(
            route=route, backfill_key=None, backfill_gen=F("backfill_gen") + 1)
    if n:
        worker_wake()
    return n == 1


def worker_wake():
    from . import worker

    worker.refresh_now(keys=[])


def backfill_candidates():
    """Trips whose route has no durations yet and whose one try isn't spent (cheap, no I/O)."""
    out = []
    for t in Trip.objects.all():
        if durations.state(t.route) == durations.PENDING and t.route_key and t.backfill_key != t.route_key:
            out.append(t)
    return out


def claim_backfill(trip):
    """Spend the try **before** any I/O: True only for the one caller whose UPDATE changed the row.
    A crash after this point leaves the try spent (no retry loop across restarts)."""
    n = Trip.objects.filter(pk=trip.pk, revision=trip.revision, route_key=trip.route_key,
                            backfill_gen=trip.backfill_gen).exclude(
        backfill_key=trip.route_key).update(backfill_key=trip.route_key)
    return n == 1


def finish_backfill(trip, route):
    """Store the backfilled route (durations "ok" or "failed") if the trip still has that route
    *and* no re-arm happened since the try was claimed (``backfill_gen``): a re-armed try is never
    overwritten by an older one's result. No revision bump: a Settings page stays valid."""
    with transaction.atomic():
        n = Trip.objects.filter(pk=trip.pk, revision=trip.revision, route_key=trip.route_key,
                                backfill_gen=trip.backfill_gen, backfill_key=trip.route_key).update(route=route)
    if n:
        _match_cache.clear()
    return n == 1


def _changed():
    from . import worker

    _match_cache.clear()
    worker.refresh_now(corridor_only=True)


# ── re-cutting stored trips when the section rules or data change ──

def _bundled_sections(trip):
    """The seed's hand-checked sections if ``trip`` is still the bundled seed route, else None."""
    seed = segments.seed()
    if trip.route_source != "bundled" or trip.route.get("polyline") != seed["route"]["polyline"]:
        return None
    return seed["sections"]


def upgrade_sections():
    """Re-cut every trip whose sections were saved under other section rules or data.

    Runs once when the worker starts. The stored route is kept (no routing
    call, no drive-time change); only the sections are cut again, so a trip
    saved before a region existed (Sun Peaks → Airdrie under 0.2) gains that
    region's sections and its border. Each write is guarded by the revision
    and the old key, and bumps the revision, so a Settings page open across
    the upgrade gets "changed by someone else" instead of saving old sections
    back. A trip that can't be cut (its crossing no longer on the route) keeps
    its sections and is tried again on the next start. Returns the trip ids re-cut.
    """
    key = segments.sections_key()
    done = []
    for trip in Trip.objects.exclude(sections_key=key):
        try:
            secs = _bundled_sections(trip)
            if secs is None:
                secs = segments.build_sections(trip.route, trip.origin_label, trip.dest_label,
                                               crossing(trip.crossing))
        except Exception as exc:  # noqa: BLE001 - one bad stored route mustn't stop the worker
            log.warning("trip %s keeps its sections: re-cut failed (%s)", trip.pk, type(exc).__name__)
            continue
        if not secs:
            log.warning("trip %s keeps its sections: re-cut made none", trip.pk)
            continue
        changed = secs != trip.sections
        fields = {"sections_key": key}
        if changed:
            fields.update(sections=secs, revision=F("revision") + 1)
        n = Trip.objects.filter(pk=trip.pk, revision=trip.revision, sections_key=trip.sections_key).update(**fields)
        if n and changed:
            done.append(trip.pk)
            log.info("trip %s re-cut into %d sections for the current regions", trip.pk, len(secs))
    if done:
        _match_cache.clear()
    return done


# ── snapshots ──

_snap_cache: dict = {}      # key → (checked_at, rev, data)
_snap_lock = threading.Lock()


def _pack(data):
    return zlib.compress(json.dumps(data, separators=(",", ":")).encode("utf-8"), 6)


def _unpack(blob):
    return json.loads(zlib.decompress(bytes(blob)).decode("utf-8"))


def save_snapshot(key, data, checked_at, rev, bbox):
    """Store a complete read made against corridor ``rev``. False when a newer one is already stored
    (a row from an older parser version is never newer: see ``Feed.parser``)."""
    blob = _pack(data)
    version = parser_version(key)
    with transaction.atomic():
        old = FeedSnapshot.objects.filter(key=key).values_list("corridor_rev", "checked_at", "parser").first()
        if old and old[2] == version and (old[0] > rev or (old[0] == rev and old[1] >= checked_at)):
            return False
        FeedSnapshot.objects.update_or_create(key=key, defaults={
            "checked_at": checked_at, "corridor_rev": rev, "bbox": list(bbox) if bbox else None,
            "payload": blob, "size": len(blob), "parser": version})
    with _snap_lock:
        _snap_cache[key] = (checked_at, rev, data)
    return True


def outdated_parsers():
    """Feed keys whose stored snapshot was made by another parser version (see ``Feed.parser``)."""
    return {k for k, v in FeedSnapshot.objects.values_list("key", "parser") if v != parser_version(k)}


def _snapshot(key):
    """``(checked_at, rev, data)`` from one row: the payload is always read in the
    same query as the time and revision it belongs to. A row made by another parser
    version is no read at all (None)."""
    row = FeedSnapshot.objects.filter(key=key).values_list("checked_at", "corridor_rev", "parser").first()
    if row is None or row[2] != parser_version(key):
        return None
    with _snap_lock:
        hit = _snap_cache.get(key)
    if hit and hit[0] == row[0] and hit[1] == row[1]:
        return hit
    # One unpack per feed at a time: after a restart every request misses at
    # once, and each unpack of the events feed costs about 8 MB of heap.
    with _load_lock(key):
        with _snap_lock:
            hit = _snap_cache.get(key)
        if hit and (hit[1], hit[0]) >= (row[1], row[0]):
            return hit
        full = FeedSnapshot.objects.filter(key=key, parser=parser_version(key)).values_list(
            "checked_at", "corridor_rev", "payload").first()
        if full is None:
            return None
        try:
            data = _unpack(full[2])
        except (ValueError, zlib.error):
            log.error("snapshot %s unreadable", key)
            return None
        with _snap_lock:
            cur = _snap_cache.get(key)
            if not cur or (cur[1], cur[0]) <= (full[1], full[0]):
                _snap_cache[key] = (full[0], full[1], data)
        return full[0], full[1], data


def last_read(key):
    """``(checked_at, data)`` of the last stored read of ``key``, or None."""
    snap = _snapshot(key)
    return (snap[0], snap[2]) if snap else None


_load_guard = threading.Lock()
_load_locks: dict = {}


def _load_lock(key):
    with _load_guard:
        return _load_locks.setdefault(key, threading.Lock())


_secret_cache = {}                # secret name → {"at": monotonic, "value": str}


def provider_key(name, refresh=False):
    """A provider's key ``name`` from the app vault ("" when unset). Never logged."""
    import time

    from bdh_sdk import secrets

    cached = _secret_cache.get(name) or {"at": 0.0, "value": None}
    if refresh or time.monotonic() - cached["at"] > SECRET_TTL:
        try:
            value = secrets.get(name, "", app=APP_ID) or ""
        except Exception as exc:  # noqa: BLE001 - the vault being down mustn't break the page
            log.error("vault read failed (%s)", type(exc).__name__)
            value = cached["value"] or ""
        cached = _secret_cache[name] = {"at": time.monotonic(), "value": value}
    return cached["value"] or ""


def wsdot_code(refresh=False):
    """The WSDOT access code from the app vault ("" when unset). Never logged."""
    return provider_key(WSDOT_SECRET, refresh)


def keys_set(refresh=False):
    """The names of the provider keys that are set in the vault."""
    return {name for name in key_names() if provider_key(name, refresh)}


def key_ok(needs_key, keys):
    """A feed (or region) needing ``needs_key`` can be read with the keys in ``keys``."""
    return not needs_key or needs_key in keys


def forget_secret_cache():
    _secret_cache.clear()


# A replaced key starts afresh. Every read of a keyed feed notes the key's generation before it
# fetches; a read that finishes after the key was replaced is dropped, so neither its snapshot nor
# its refusal outlives the old key. One lock orders "replace" against "store a keyed read".
#
# Single-worker assumption: the generation counter and the lock live in this process's memory. That
# holds because the SDK runtime serves the app with uvicorn, ``workers=1``, and the poller runs in
# that same process. With several workers or a separate poller process, a key saved in one would
# not bump the counter in another, and a read in flight there could store the old key's result; the
# generation would then have to move into the database (a row bumped in the same transaction).
_key_gen: dict = {}               # secret name → generation
_key_lock = threading.Lock()


def key_generation(name):
    return _key_gen.get(name, 0)


def store_keyed_read(name, gen, write):
    """Run ``write()`` (store a read made with generation ``gen`` of key ``name``) unless the key
    was replaced since; True when it ran."""
    if not name:
        write()
        return True
    with _key_lock:
        if _key_gen.get(name, 0) != gen:
            return False
        write()
        return True


def forget_key_reads(name):
    """The key ``name`` was replaced: drop every snapshot and check its feeds made with the old key,
    so a refusal or a snapshot of the old key can't speak for the new one. Its feeds read "not read
    yet" until the new key's first reads."""
    feeds = [k for k, f in FEEDS.items() if f.needs_key == name]
    with _key_lock:
        _key_gen[name] = _key_gen.get(name, 0) + 1
        with transaction.atomic():
            FeedSnapshot.objects.filter(key__in=feeds).delete()
            ProviderCheck.objects.filter(key__in=feeds).update(checked_at=None, ok=False, error="", failures=0,
                                                               next_at=None)
        with _snap_lock:
            for k in feeds:
                _snap_cache.pop(k, None)
        _match_cache.clear()


class Loaded(tuple):
    """``(data, meta, outdated)`` plus ``rev``, the corridor revision the snapshots were checked against."""

    rev = None


def load_feeds():
    """``(data, meta, outdated)`` for ``state``: current snapshots only.

    A corridor-bound snapshot from an older corridor revision counts as
    missing (its sections show Checking) and is listed in ``outdated``.
    """
    rev, _ = corridor()
    keys = keys_set()
    checks = {c.key: c for c in ProviderCheck.objects.all()}
    data, meta, outdated = {}, {}, []
    for key, f in FEEDS.items():
        configured = key_ok(f.needs_key, keys)
        snap = _snapshot(key) if configured else None
        if snap and f.corridor and snap[1] != rev:
            outdated.append(key)
            snap = None
        chk = checks.get(key)
        data[key] = snap[2] if snap else {"records": []}
        meta[key] = {"checked_at": snap[0] if snap else None, "configured": configured,
                     "error": chk.error if chk and not chk.ok else None}
    out = Loaded((data, meta, outdated))
    out.rev = rev
    return out


# ── the pipeline ──

_match_cache: dict = {}     # trip pk → (key, matched): the latest version only
_match_lock = threading.Lock()


def _version(meta):
    return tuple(sorted((k, v["checked_at"].isoformat() if v["checked_at"] else "") for k, v in meta.items()))


data_version = _version


def matched(trip, data, meta):
    """The trip's matched sections for these feeds, computed once per feed version.

    The cache holds one entry per trip, the latest version: feeds finish at
    different times, so every poll round makes several versions and none is
    asked for again once a newer one exists. Keeping old ones (up to 17 before)
    held that many copies of the matched records. A miss is computed under one
    lock, so requests arriving together don't each build the same match.
    """
    key = (trip.revision, _version(meta))
    got = _match_cache.get(trip.pk)
    if got is not None and got[0] == key:
        return got[1]
    with _match_lock:
        got = _match_cache.get(trip.pk)
        if got is not None and got[0] == key:
            return got[1]
        secs = trip.sections
        roads = {k for s in secs for sp in s["spans"] for k in sp[2]}
        hit = match.match_trip(roads, secs, line_of(trip), data)
        _match_cache[trip.pk] = (key, hit)
    return hit


def borders_for(trip, data):
    out = {}
    if not trip.crossing:
        return out
    for key, into in (("border.cbp", "US"), ("border.cbsa", "CA")):
        out[into] = next((r for r in data.get(key, {}).get("records", []) if r.get("crossing") == trip.crossing),
                         None)
    return out


def fmt():
    from bdh_sdk import location, units

    try:
        imperial = units.system() == units.IMPERIAL
    except Exception:  # noqa: BLE001 - the broker being away mustn't break the page
        imperial = False
    try:
        tz = location.tzinfo()
    except Exception:  # noqa: BLE001
        tz = timezone.utc
    return text.Fmt(imperial, tz)


class TripGone(Exception):
    """The trip was deleted while its page or summary was being built."""


PIN_TRIES = 3


def trip_state(trip, direction, now=None, loaded=None):
    """Everything the page, fragment and voice need for one trip and direction.

    The trip row and the feed snapshots are pinned to one corridor revision:
    the revision is read before the trip and again after the snapshots, and a
    change in between (a trip edit committed mid-read) means the trip and the
    feeds may not belong together, so it reads again. After ``PIN_TRIES`` the
    answer is Unknown, never a verdict on mixed geometry. ``st["trip"]`` is the
    trip row actually used. Raises :class:`TripGone` if the trip was deleted.
    """
    from . import worker

    now = now or now_utc()
    for _ in range(PIN_TRIES):
        rev_before = corridor()[0]
        row = Trip.objects.filter(pk=trip.pk).first()
        if row is None:
            raise TripGone()
        got = loaded if loaded is not None else load_feeds()
        loaded = None
        got_rev = getattr(got, "rev", None)
        if corridor()[0] == rev_before and got_rev in (None, rev_before):
            return _evaluate(row, direction, now, got)
        worker.refresh_now(corridor_only=True)
    return _unpinned(row, direction, now)


def _evaluate(trip, direction, now, loaded):
    from . import worker

    data, meta, outdated = loaded
    if outdated:
        worker.refresh_now(corridor_only=True)
    m = matched(trip, data, meta)
    starting = bool(outdated) or worker.starting(now)
    borders = borders_for(trip, data) if trip.crossing else None
    st = state.evaluate(trip_dict(trip), trip.sections, m, meta, direction, now, fmt(),
                        borders, starting=starting)
    st["matched"] = m
    st["meta"] = meta
    st["trip"] = trip
    st["inputs"] = (m, meta, borders)
    st["estimate"] = estimate.for_trip(trip, trip.route, trip.sections, st, now)
    return st


def state_at(st, t, fmt_=None, held=False):
    """``st`` re-evaluated at a later time ``t`` on the same data (no fetch, no start-up "checking").

    ``held``: the page has skipped some earlier change times (the step budget), so anything but a
    closure may be out of date. Every section that isn't Closed reads Unknown, the banner is Closed
    or Unknown, and there is no drive time; closures stay exact."""
    trip, (m, meta, borders) = st["trip"], st["inputs"]
    out = state.evaluate(trip_dict(trip), trip.sections, m, meta, st["direction"], t, fmt_ or fmt(),
                         borders, starting=False)
    out.update(matched=m, meta=meta, trip=trip, inputs=st["inputs"])
    if held:
        _hold(out)
        out["estimate"] = dict(estimate.for_trip(trip, trip.route, trip.sections, out, t), ok=False,
                               minutes=None, parts=[], notes=[], row_delays={}, withhold_at=None)
        if out["state"] != "closed":
            out["estimate"]["why"] = estimate.WHY_CHECKING
        return out
    out["estimate"] = estimate.for_trip(trip, trip.route, trip.sections, out, t)
    return out


HELD_NOTE = "Waiting for an update"
HELD_REASON = "This page hasn’t been able to update. Check the road reports before you leave."


def _hold(out):
    for r in out["rows"]:
        if r["state"] != "closed":
            r.update(state="unknown", note=HELD_NOTE, expires_at=None)
    if out["state"] != "closed":
        out.update(state="unknown", word="Unknown", reason=HELD_REASON, stale_banner=False)
    out["expires_at"] = None


def change_times(st, now, kinds=False):
    trip, (m, meta, borders) = st["trip"], st["inputs"]
    return state.change_times(trip.sections, m, meta, borders, now, kinds=kinds)


def _unpinned(trip, direction, now):
    """Unknown for every section: the trip kept changing under the read."""
    meta = {k: {"checked_at": None, "configured": True, "error": "The trip changed while it was being read."}
            for k in FEEDS}
    data = {k: {"records": []} for k in FEEDS}
    st = _evaluate(trip, direction, now, (data, meta, []))
    if st["state"] in ("open", "caution", "closed", "checking"):  # belt and braces: never a verdict
        st.update(state="unknown", word="Unknown", reason="The trip was being changed. Try again in a moment.")
    return st


def regions_needing_setup(trip):
    """Provider names this trip needs but which aren't configured ("WSDOT")."""
    keys = keys_set()
    out = []
    for s in trip.sections:
        cfg = REGIONS.get(s["region"])
        if cfg and not key_ok(cfg.get("needs_key"), keys) and cfg["provider"] not in out:
            out.append(cfg["provider"])
    return out


def key_state(name, keys=None, checks=None):
    """``"missing"``, ``"rejected"`` (the provider turned the saved key down on its latest read of
    any feed that needs it) or ``"ok"`` for the provider key ``name``."""
    keys = keys_set() if keys is None else keys
    if name not in keys:
        return "missing"
    checks = ProviderCheck.objects.all() if checks is None else checks
    if key_refused(name, {c.key: c.error for c in checks if not c.ok}):
        return "rejected"
    return "ok"


def key_problems(trip):
    """``[(region config, "missing" | "rejected")]`` for the keyed providers this trip needs, in route order."""
    keys, checks = keys_set(), list(ProviderCheck.objects.all())
    out, seen = [], set()
    for s in trip.sections:
        cfg = REGIONS.get(s["region"])
        name = (cfg or {}).get("needs_key")
        if not name or name in seen:
            continue
        seen.add(name)
        state = key_state(name, keys, checks)
        if state != "ok":
            out.append((cfg, state))
    return out


def camera(cam_id):
    """The matched camera record ``cam_id`` on any current trip, else None (the proxy's allowlist)."""
    data, meta, _ = load_feeds()
    for t in trips():
        for sec in matched(t, data, meta)["sections"].values():
            for cam in sec["cameras"]:
                if cam["id"] == cam_id:
                    return cam
    return None


def seed_fields():
    """The bundled Sun Peaks ↔ Sumas trip (no routing call)."""
    seed = segments.seed()
    route = dict(seed["route"], crossing_at_end=True)
    return {
        "name": seed["name"], "origin_label": seed["origin"]["name"], "origin_lat": seed["origin"]["lat"],
        "origin_lon": seed["origin"]["lon"], "dest_label": seed["dest"]["name"],
        "dest_lat": seed["dest"]["lat"], "dest_lon": seed["dest"]["lon"], "crossing": seed["crossing"] or "",
        "shown_first": True, "position": 0, "route": route, "sections": seed["sections"],
        "sections_key": segments.sections_key(),
        "route_source": "bundled", "built_at": now_utc(),
    }
