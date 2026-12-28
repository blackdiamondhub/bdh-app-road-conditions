"""0.3.0b2: stamp each feed snapshot with the parser version that made it.

Every existing row gets 1. A feed whose parser is now newer (511 Alberta winter
roads: 0.3.0b1 stored empty reads of the live string-shaped polylines) ignores
the old row on read and is read again at once (``store._snapshot``,
``worker._tick``). No data step, no network I/O. Reverse drops the column.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("road_conditions", "0005_sections_key")]
    operations = [
        migrations.AddField("feedsnapshot", "parser", models.PositiveIntegerField(default=1)),
    ]
