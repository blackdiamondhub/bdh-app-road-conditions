"""0.2 drops the Tesla Supercharger feed.

Forward deletes only that feed's cached snapshot and its check row (keyed
``superchargers``); trips, the other feeds' snapshots and the camera cache are
untouched. Nothing is compacted here or at startup: SQLite reuses the freed
pages, and an on-demand app shouldn't rewrite or lock its database on start.

Reverse is a deliberate no-op. A rollback to 0.1.x has no snapshot for its
``superchargers`` feed, so its poller treats the feed as due and fetches it
again on its next tick, the same as on a fresh install.
"""
from django.db import migrations

KEY = "superchargers"


def drop(apps, schema_editor):
    for name in ("FeedSnapshot", "ProviderCheck"):
        apps.get_model("road_conditions", name).objects.filter(key=KEY).delete()


class Migration(migrations.Migration):
    dependencies = [("road_conditions", "0002_seed")]
    operations = [migrations.RunPython(drop, migrations.RunPython.noop)]
