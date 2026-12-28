"""SQLite models (the app's own ``/data/app.sqlite3``).

A trip's route and sections are stored as JSON on the trip row itself, so a
save writes inputs, route and sections in one UPDATE guarded by the trip's
``revision`` (no separate Route/Section rows to keep in step).
"""
from django.db import models


class Trip(models.Model):
    name = models.CharField(max_length=80)
    origin_label = models.CharField(max_length=80)
    origin_lat = models.FloatField()
    origin_lon = models.FloatField()
    dest_label = models.CharField(max_length=80)
    dest_lat = models.FloatField()
    dest_lon = models.FloatField()
    # Key into data/crossings.json ("sumas") or "" for a trip with no border.
    crossing = models.CharField(max_length=32, blank=True, default="")
    shown_first = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)
    # Bumped with every change (inputs, route, delete, reorder): optimistic concurrency for Settings.
    revision = models.PositiveIntegerField(default=1)
    route = models.JSONField()        # {"polyline6", "length_m", "steps": [...], ...}
    sections = models.JSONField()     # segments.build_sections() output
    # segments.sections_key() the sections were cut under; "" (saved before 0.3) or another key means
    # the worker re-cuts them from the stored route on start (store.upgrade_sections).
    sections_key = models.CharField(max_length=64, blank=True, default="")
    route_source = models.CharField(max_length=16, default="bundled")   # bundled | osrm
    built_at = models.DateTimeField()
    # Drive times (durations.py). route_key is the route's identity (waypoints + geometry), set only
    # when a route is written. backfill_key == route_key means the one automatic OSRM try for this
    # route is spent; a route save or an explicit rebuild clears it. Neither bumps ``revision``.
    route_key = models.CharField(max_length=64, blank=True, default="")
    backfill_key = models.CharField(max_length=64, null=True, blank=True)
    # Bumped by every re-arm (route write, explicit rebuild): a try claimed under an older
    # generation can't store its result over the re-armed state.
    backfill_gen = models.PositiveIntegerField(default=0)
    # An admin's "typical drive time" for the trip in seconds; None uses the calibrated time.
    typical_drive_s = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-shown_first", "position", "id")

    def __str__(self):
        return self.name


class Corridor(models.Model):
    """One row: the revision and padded bbox of all trips together.

    Written in the same transaction as any trip change, so a refresh that
    reads both at fetch start sees one committed state.
    """

    rev = models.PositiveIntegerField(default=0)
    bbox = models.JSONField(null=True)


class FeedSnapshot(models.Model):
    """The last good read of one feed (zlib JSON of the parsed records)."""

    key = models.CharField(max_length=40, unique=True)
    checked_at = models.DateTimeField()
    corridor_rev = models.PositiveIntegerField(default=0)
    bbox = models.JSONField(null=True)
    payload = models.BinaryField()
    size = models.PositiveIntegerField(default=0)
    parser = models.PositiveIntegerField(default=1)     # Feed.parser of the read (providers.base)


class ProviderCheck(models.Model):
    """The outcome of the latest read of one feed (good or bad), for Settings and backoff."""

    key = models.CharField(max_length=40, unique=True)
    checked_at = models.DateTimeField(null=True)
    ok = models.BooleanField(default=False)
    error = models.CharField(max_length=120, blank=True, default="")
    failures = models.PositiveIntegerField(default=0)
    next_at = models.DateTimeField(null=True)


class CamImage(models.Model):
    """A proxied camera image on disk under ``/data/cams``."""

    key = models.CharField(max_length=80, unique=True)
    fetched_at = models.DateTimeField()
    used_at = models.DateTimeField()
    image_time = models.DateTimeField(null=True)
    content_type = models.CharField(max_length=16)
    size = models.PositiveIntegerField()
    file = models.CharField(max_length=64)


class HttpCache(models.Model):
    """Photon and OSRM answers, keyed by the request, so a public service is never asked twice."""

    key = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField()
    body = models.JSONField()


class RouteDraft(models.Model):
    """A route preview built in Settings, waiting to be saved onto a trip."""

    token = models.CharField(max_length=32, unique=True)
    trip_id = models.PositiveIntegerField(null=True)   # None for a new trip
    base_revision = models.PositiveIntegerField(default=0)
    inputs_hash = models.CharField(max_length=64)
    inputs = models.JSONField()
    route = models.JSONField()
    sections = models.JSONField()
    created_at = models.DateTimeField()
