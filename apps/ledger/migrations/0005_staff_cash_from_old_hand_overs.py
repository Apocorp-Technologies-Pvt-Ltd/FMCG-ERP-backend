# apps/ledger/migrations/0005 — carries the money already handed over into the new running balances, so every
# person's "money with staff" stays exactly what it was before 7 Dec 2026:
#   * a payment the owner received himself is marked `to_owner` (it was never with staff);
#   * a payment already handed over is fully `settled`;
#   * each old "Received from them" click becomes one HandOver line (same person, same moment, same total), so the
#     person's statement shows it.
# Cancelled payments are left out of the hand-over totals, as they were left out of "money with staff".
from collections import defaultdict

from django.db import migrations
from django.db.models import F


def forward(apps, schema_editor):
    Payment = apps.get_model('ledger', 'Payment')
    HandOver = apps.get_model('ledger', 'HandOver')
    handed = Payment.objects.filter(handed_over=True)
    # the owner's own receipts: record_payment marked them handed over by the receiver, at the moment received
    handed.filter(received_by_user__isnull=False, handed_over_by=F('received_by_user'),
                  handed_over_at=F('received_at')).update(to_owner=True)
    handed.update(settled=F('amount'))

    groups = defaultdict(lambda: 0)
    rows = (handed.filter(to_owner=False, voided=False)
            .values_list('company_id', 'received_by_user_id', 'received_by_driver_id', 'handed_over_at',
                         'handed_over_by_id', 'amount'))
    for company_id, user_id, driver_id, at, by_id, amount in rows:
        groups[(company_id, user_id, driver_id, at, by_id)] += amount
    HandOver.objects.bulk_create([
        HandOver(company_id=company_id, holder_user_id=user_id, holder_driver_id=driver_id, at=at, amount=amount,
                 received_by_id=by_id, created_by_id=by_id, note='Received in full (before part hand-overs)')
        for (company_id, user_id, driver_id, at, by_id), amount in groups.items()
        if at is not None and by_id is not None and amount > 0
    ])


def backward(apps, schema_editor):
    apps.get_model('ledger', 'HandOver').objects.filter(note='Received in full (before part hand-overs)').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('ledger', '0004_expenses_and_staff_cash'),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
