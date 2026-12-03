# Deliveries made before trips existed: each driver's stops on one day become one trip, the way the old day's trip sheet
# grouped them (stops sorted by area, then dispatch time). The trips are numbered DS/<year>/0001 … in time order, in the
# same series new trips continue from.
from collections import defaultdict

from django.db import migrations

TRIP_PREFIX = 'DS'


def fy_label(on_date, start_month):
    if start_month == 1:
        return str(on_date.year)
    start_year = on_date.year if on_date.month >= start_month else on_date.year - 1
    return f'{start_year % 100:02d}-{(start_year + 1) % 100:02d}'


def forwards(apps, schema_editor):
    Dispatch = apps.get_model('logistics', 'Dispatch')
    Trip = apps.get_model('logistics', 'Trip')
    Sequence = apps.get_model('core', 'Sequence')
    Company = apps.get_model('accounts', 'Company')

    groups = defaultdict(list)
    for stop in Dispatch.objects.filter(trip__isnull=True).order_by('dispatched_at', 'id'):
        groups[(stop.company_id, stop.driver_id, stop.trip_date)].append(stop)
    start_month = dict(Company.objects.values_list('id', 'fy_start_month'))
    for (company_id, driver_id, day), stops in sorted(groups.items(), key=lambda g: (g[0][0], g[1][0].dispatched_at, g[1][0].id)):
        fy = fy_label(day, start_month[company_id])
        seq, _ = Sequence.objects.get_or_create(company_id=company_id, series='trip', fy=fy, defaults={'last': 0})
        seq.last += 1
        seq.save(update_fields=['last'])
        out = [s for s in stops if s.outcome == 'pending']
        recorded = [s.recorded_at for s in stops if s.recorded_at]
        first = stops[0]
        trip = Trip.objects.create(
            company_id=company_id, number=f'{TRIP_PREFIX}/{fy}/{seq.last:04d}', trip_date=day,
            dispatched_at=first.dispatched_at, driver_id=driver_id,
            vehicle_id=next((s.vehicle_id for s in stops if s.vehicle_id), None),
            vehicle_number=next((s.vehicle_number for s in stops if s.vehicle_number), ''),
            status='out' if out else 'back', back_at=None if out else (max(recorded) if recorded else None),
            created_by_id=first.created_by_id)
        for i, stop in enumerate(sorted(stops, key=lambda s: ((s.area or '').lower(), s.dispatched_at, s.id)), start=1):
            stop.trip = trip
            stop.stop_no = i
            stop.save(update_fields=['trip', 'stop_no'])


def backwards(apps, schema_editor):
    Dispatch = apps.get_model('logistics', 'Dispatch')
    Trip = apps.get_model('logistics', 'Trip')
    Sequence = apps.get_model('core', 'Sequence')
    Dispatch.objects.update(trip=None, stop_no=1)
    Trip.objects.all().delete()
    Sequence.objects.filter(series='trip').delete()


class Migration(migrations.Migration):
    dependencies = [
        ('logistics', '0006_trips'),
        ('core', '0001_initial'),
        ('accounts', '0005_rights_to_permissions'),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
