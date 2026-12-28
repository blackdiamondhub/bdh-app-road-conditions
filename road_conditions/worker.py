"""The feed poller: one thread per app process, started from ``apps.ready``.

Each feed is read on its own interval (``Feed.interval_s``) through a small
pool. A per-feed lock means a slow read is never overlapped by the next one
(a due feed that is still running is skipped). Failures back off 5 → 10 → 15
minutes or honour ``Retry-After``; the last good snapshot stays in place.

A refresh reads the corridor revision and bbox together at fetch start and
stores them with the result, so a read that straddles a trip edit can't
become current for the new corridor (see ``store``).
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from django.db import close_old_connections

from . import state, store
from .models import ProviderCheck
from .providers import FEEDS, REGIONS, FetchContext, Http, ProviderError
from .providers.base import backoff, parse_turn

log = logging.getLogger(__name__)

TICK = 15                 # seconds between due checks
POOL = 4
CAM_SWEEP = 3600

SCHEMA_POLL = 1.0
MIGRATE_WAIT = 600        # seconds between "still waiting for migrate" warnings
_wake = threading.Event()
_migrated = threading.Event()   # set by post_migrate: this process's migrate has finished
_start_lock = threading.Lock()
_started_at = None
_feed_locks = {key: threading.Lock() for key in FEEDS}
_done = threading.Condition()
_completed = {}           # feed key → count of finished reads (ok or not)
_force = set()
_force_lock = threading.Lock()
_pool = None
_http = None


def should_start(argv=None):
    if os.environ.get("BDH_ROAD_CONDITIONS_WORKER", "").lower() in ("0", "false", "off"):
        return False
    argv = sys.argv if argv is None else argv
    if not argv:
        return False
    if runs_migrate(argv):
        return True
    if "daphne" in os.path.basename(argv[0]):
        return True
    return (len(argv) > 1 and argv[1] == "runserver"
            and (os.environ.get("RUN_MAIN") == "true" or "--noreload" in argv))


def runs_migrate(argv=None):
    """True in the SDK runtime's server process, which runs ``migrate`` itself right after
    ``django.setup()`` (and so after this poller starts), then serves."""
    argv = sys.argv if argv is None else argv
    return bool(argv) and argv[0].replace("\\", "/").split("/")[-3:] == ["bdh_sdk", "runtime", "__main__.py"]


def migrated(sender=None, **kwargs):
    """``post_migrate`` receiver (connected in ``apps.ready``): this process's migrate has finished."""
    _migrated.set()


def maybe_start():
    if should_start():
        start(after_migrate=runs_migrate())
        return True
    return False


def start(after_migrate=False):
    """Start the poller. ``after_migrate``: this process runs ``migrate`` after starting us, so the
    poller touches no database until that migrate has finished (see :func:`wait_until_migrated`)."""
    global _started_at, _pool, _http
    with _start_lock:
        if _started_at is not None:
            return
        _started_at = datetime.now(timezone.utc)
        _pool = ThreadPoolExecutor(POOL, thread_name_prefix="rc-feed")
        _http = Http()
    threading.Thread(target=_loop, args=(after_migrate,), name="rc-poller", daemon=True).start()


def running():
    return _started_at is not None


def starting(now):
    """True for the first minute after start while no events read has finished."""
    return (_started_at is not None and now - _started_at < state.CHECKING_FOR
            and not any(_completed.get(cfg["events"]) for cfg in REGIONS.values()))


def refresh_now(keys=None, corridor_only=False):
    """Make feeds due now (all, ``keys``, or every corridor-bound feed) and wake the poller."""
    if keys is None:
        keys = [k for k, f in FEEDS.items() if f.corridor or not corridor_only]
    with _force_lock:
        _force.update(keys)
    _wake.set()


def wait_for(keys, timeout):
    """Block up to ``timeout`` s until every feed in ``keys`` finishes a read started after this call."""
    if not running() or timeout <= 0:
        return False
    with _done:
        seen = {k: _completed.get(k, 0) for k in keys}
    refresh_now(keys)
    with _done:
        return _done.wait_for(lambda: all(_completed.get(k, 0) > seen[k] for k in keys), timeout)


def schema_ready():
    """True once this app's migrations are applied.

    Only for processes that don't run ``migrate`` themselves (runserver, daphne): it opens a
    database connection, which must never happen while this process's own migrate runs.
    """
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    try:
        ex = MigrationExecutor(connection)
        targets = [n for n in ex.loader.graph.leaf_nodes() if n[0] == "road_conditions"]
        return not ex.migration_plan(targets)
    except Exception:  # noqa: BLE001 - the database isn't there yet either
        return False


def wait_for_schema(sleep=time.sleep, ready=None):
    ready = ready or schema_ready
    while not ready():
        close_old_connections()
        sleep(SCHEMA_POLL)


def wait_until_migrated(after_migrate, warn_every=None):
    """Block until the database can be used.

    In the SDK runtime the poller starts inside ``django.setup()``, and the runtime then runs
    ``migrate`` in this process. The poller must not open a connection before that migrate has
    finished: on a new data volume each new SQLite connection switches the file to WAL
    (the runtime's ``init_command``), and two connections doing that at once can fail the
    other one at once with "database is locked", busy timeout or not. That killed the
    runtime's own migrate (0.3.0b2 image smoke). So wait for ``post_migrate`` without touching
    the database, however long it takes: a slow migrate is still a migrate, and only its signal
    proves it has finished. A warning is logged every ``warn_every`` seconds meanwhile.
    """
    if not after_migrate:
        wait_for_schema()
        return
    warn_every = warn_every or MIGRATE_WAIT
    waited = 0
    while not _migrated.wait(warn_every):
        waited += warn_every
        log.warning("still waiting for this process's migrate to finish (%gs); not polling yet", waited)


def _loop(after_migrate=False):
    wait_until_migrated(after_migrate)
    try:
        store.upgrade_sections()
    except Exception as exc:  # noqa: BLE001 - a failed re-cut leaves the old sections; polling goes on
        log.error("section upgrade failed (%s)", type(exc).__name__)
    finally:
        close_old_connections()
    last_sweep = 0.0
    while True:
        _wake.clear()
        try:
            _tick()
            backfill(_http)
            if time.monotonic() - last_sweep > CAM_SWEEP:
                last_sweep = time.monotonic()
                from . import camproxy

                camproxy.sweep()
        except Exception as exc:  # noqa: BLE001 - the poller must survive anything
            log.error("poller tick failed (%s)", type(exc).__name__)
        finally:
            close_old_connections()
        _wake.wait(TICK)


def _tick():
    """Submit every due feed. A forced refresh (a trip edit, a voice request)
    makes a feed due now unless it is backing off after a failure; a forced
    feed whose read is already running stays pending for the next tick, so the
    read for the new corridor revision isn't lost."""
    now = datetime.now(timezone.utc)
    keys = store.keys_set()
    with _force_lock:
        forced = set(_force)
        _force.clear()
    due = {k: (n, ok) for k, n, ok in ProviderCheck.objects.values_list("key", "next_at", "ok")}
    reparse = store.outdated_parsers()       # stored by an older parser: read again now
    pending = set()
    for key, f in FEEDS.items():
        if not store.key_ok(f.needs_key, keys):
            continue
        next_at, ok = due.get(key, (None, True))
        backing_off = not ok and next_at is not None and next_at > now
        if next_at is None or next_at <= now or ((key in forced or key in reparse) and not backing_off):
            if _feed_locks[key].acquire(blocking=False):
                _pool.submit(_run, key)
            elif key in forced:
                pending.add(key)
    if pending:
        with _force_lock:
            _force.update(pending)


def backfill(http):
    """Give each untimed route its one automatic OSRM try (cache first). The try is claimed in the
    database before any I/O, so restarts, crashes and a second process can't add tries; only a
    route save or an explicit rebuild in Settings re-arms it. Returns the number of tries made."""
    from . import durations as D
    from . import routing, segments

    tries = 0
    for trip in store.backfill_candidates():
        if not store.claim_backfill(trip):
            continue
        tries += 1
        points = [(trip.origin_lat, trip.origin_lon), (trip.dest_lat, trip.dest_lon)]
        route = dict(trip.route, durations=D.FAILED)
        try:
            body = routing.route(points, http)
            fresh = segments.route_from_osrm(body)
            if D.same_route(trip.route, fresh, points[0], points[1], D.osrm_waypoints(body)):
                route = D.with_durations(trip.route, fresh)
            else:
                log.info("trip %s: drive times not added (OSRM gave another route)", trip.pk)
        except routing.Busy:
            log.info("trip %s: drive times not added (route service busy)", trip.pk)
        except Exception as exc:  # noqa: BLE001 - one failed try, never a crash
            log.info("trip %s: drive times not added (%s)", trip.pk, type(exc).__name__)
        store.finish_backfill(trip, route)
    return tries


def _run(key):
    try:
        run_feed(key, _http)
    except Exception as exc:  # noqa: BLE001
        log.error("%s: read failed (%s)", key, type(exc).__name__)
    finally:
        _feed_locks[key].release()
        close_old_connections()
        with _done:
            _completed[key] = _completed.get(key, 0) + 1
            _done.notify_all()
        with _force_lock:
            if key in _force:
                _wake.set()  # a refresh was asked for while this read ran: do it now


def run_feed(key, http, now=None):
    """Read one feed and store it. Returns True when a snapshot was stored.

    The read runs in a parse turn: downloads overlap, but only one feed at a time holds its
    downloaded body, parsed records and packed snapshot (see ``providers.base.parse_turn``)."""
    with parse_turn():
        return _read_and_store(key, http, now)


def _read_and_store(key, http, now):
    f = FEEDS[key]
    rev, bbox = store.corridor()                  # one committed row: revision and bbox together
    started = now or datetime.now(timezone.utc)
    secrets = {}
    gen = store.key_generation(f.needs_key) if f.needs_key else 0   # before the key is read
    if f.needs_key:
        code = store.provider_key(f.needs_key)
        if not code:
            return False
        secrets[f.needs_key] = code
    previous = store.last_read(key) if f.keeps_previous else None
    ctx = FetchContext(bbox=bbox if f.corridor else None, secrets=secrets, http=http, now=started,
                       previous=previous)
    try:
        data = f.fetch(ctx)
    except ProviderError as exc:
        if not store.store_keyed_read(f.needs_key, gen, lambda: _failed(key, exc.reason, exc.retry_after)):
            log.info("%s: read made with a replaced key dropped", key)
        return False
    except Exception as exc:  # noqa: BLE001 - a parser bug is a failed read, never a crash
        reason = f"{type(exc).__name__} in the parser"
        store.store_keyed_read(f.needs_key, gen, lambda: _failed(key, reason, None))
        return False
    out = []

    def write():
        out.append(store.save_snapshot(key, data, started, rev, bbox if f.corridor else None))
        ProviderCheck.objects.update_or_create(key=key, defaults={
            "checked_at": started, "ok": True, "error": "", "failures": 0,
            "next_at": started + timedelta(seconds=f.interval_s)})

    if not store.store_keyed_read(f.needs_key, gen, write):
        log.info("%s: read made with a replaced key dropped", key)
        return False
    return out[0]


def _failed(key, reason, retry_after):
    now = datetime.now(timezone.utc)
    chk, _ = ProviderCheck.objects.get_or_create(key=key)
    chk.failures += 1
    chk.ok = False
    chk.checked_at = now
    chk.error = reason[:120]
    chk.next_at = now + timedelta(seconds=backoff(chk.failures, retry_after))
    chk.save()
    log.warning("%s: %s (retry in %ds)", key, chk.error, (chk.next_at - now).total_seconds())
