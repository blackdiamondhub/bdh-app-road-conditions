"""0.3 regions: remember which section rules a trip's sections were cut under.

Every existing row gets "" (no data step, no network I/O): the worker re-cuts
those trips from their stored routes on its next start
(``store.upgrade_sections``), so a trip saved by 0.2 (e.g. Sun Peaks → Airdrie,
whose Alberta part was "End of coverage") gains Alberta sections without an
admin rebuilding it. Reverse drops the column.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("road_conditions", "0004_drive_times")]
    operations = [
        migrations.AddField("trip", "sections_key", models.CharField(max_length=64, blank=True, default="")),
    ]
