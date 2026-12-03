# Every stop belongs to a trip (0007 gave the old ones theirs). A separate migration: PostgreSQL cannot change the column
# in the same transaction that just filled it.
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('logistics', '0007_trips_backfill'),
    ]

    operations = [
        migrations.AlterField(
            model_name='dispatch',
            name='trip',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='stops', to='logistics.trip'),
        ),
    ]
