# apps/ledger/services.py — can balances, deposits, payments, who holds the money, and expenses.
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from apps.accounts.models import User
from apps.masters.models import Driver
from apps.sales.models import SalesOrder
from core.api import clean_text
from core.exceptions import RuleError
from core.models import audit
from core.money import ZERO, inr, q2
from core.numbering import next_document_number
from core.permissions import OWNER, can, is_owner, need

from .models import CanEntry, Expense, ExpenseCategory, HandOver, Payment

O = SalesOrder
MAX_CANS = 1000
MAX_AMOUNT = Decimal('100000000')


# ── cans ─────────────────────────────────────────────────────────────────────────────────────────────────────────────

def _posted(customer):
    done = CanEntry.objects.filter(customer=customer).aggregate(out=Sum('cans_out'), inn=Sum('cans_in'), dep=Sum('deposit'))
    return (done['out'] or 0) - (done['inn'] or 0), done['dep'] or ZERO


def _open_orders(customer, exclude_order=None):
    """Orders whose cans are not counted yet (not delivered, not cancelled)."""
    qs = (SalesOrder.objects.filter(customer=customer).exclude(status__in=[O.DELIVERED, O.CANCELLED])
          .filter(can_entries__isnull=True))
    if exclude_order is not None and exclude_order.pk:
        qs = qs.exclude(pk=exclude_order.pk)
    return qs


def promised_give_back(order, rate):
    """Deposit an open order will give back: its deposit is (cans out × rate) − give-back."""
    return max(ZERO, order.cans_out * rate - order.deposit)


def customer_cans(customer, exclude_order=None):
    """Cans and deposit the customer holds now, what open orders will change, and how many empties / how much deposit
    are still free to be given back on a new order (other open orders' promised empties and refunds taken off)."""
    cans, deposit = _posted(customer)
    rate = customer.company.can_deposit
    open_orders = list(_open_orders(customer, exclude_order).only('cans_out', 'cans_returned', 'previous_cans', 'deposit'))
    promised_cans = sum(max(0, o.cans_returned - o.previous_cans) for o in open_orders)
    promised_deposit = sum((promised_give_back(o, rate) for o in open_orders), ZERO)
    return {
        'cans': cans,
        'deposit': deposit,
        'open_cans_out': sum(o.cans_out for o in open_orders),
        'open_cans_in': sum(o.cans_returned for o in open_orders),
        'open_deposit': sum((o.deposit for o in open_orders), ZERO),
        'available_cans': max(0, cans - promised_cans),
        'available_deposit': max(ZERO, deposit - promised_deposit),
        'deposit_per_can': rate,
    }


def order_deposit(cans_out, cans_returned, rate, refundable):
    """₹ per can for every full can going out, minus ₹ per can for every empty coming back — but never more back than
    the deposit the customer has paid (cans they held before any deposit was taken give nothing back)."""
    return q2(cans_out * rate - min(cans_returned * rate, refundable))


def settle_order_cans(order):
    """At delivery / collection: checks the empties against the cans the customer really holds now and fixes the
    deposit with today's balance. The caller saves the order and then calls post_order_cans."""
    held_cans, held_deposit = _posted(order.customer)
    if order.previous_cans > order.cans_returned:
        raise RuleError('Previous untracked cans cannot be more than empty cans brought back.')
    tracked_returned = order.cans_returned - order.previous_cans
    if tracked_returned > held_cans:
        if order.previous_cans:
            raise RuleError(f'{order.customer.name} holds only {held_cans} tracked can{"" if held_cans == 1 else "s"}, '
                            f'so {tracked_returned} tracked empties cannot come back. Correct the number of empty cans.')
        raise RuleError(f'{order.customer.name} holds only {held_cans} can{"" if held_cans == 1 else "s"}, '
                        f'so {order.cans_returned} empties cannot come back. Correct the number of empty cans.')
    order.deposit = order_deposit(order.cans_out, order.cans_returned, order.company.can_deposit, held_deposit)


def post_order_cans(user, order, at=None, returns_only=False):
    """Counts an order's cans once: when it is delivered / collected (or only the empties, if it is cancelled after
    the customer already handed them over)."""
    if CanEntry.objects.filter(order=order).exists():
        return None
    held_cans, held_deposit = _posted(order.customer)
    previous = min(order.previous_cans, order.cans_returned)
    when = at or timezone.now()
    if returns_only:
        # a cancelled order: the empties already handed over stay counted (never more than held + previous), and
        # their deposit is owed back — never more than was paid
        cans_in = min(order.cans_returned, held_cans + previous)
        previous_used = max(0, min(previous, cans_in))
        cans_out, deposit = 0, -min(cans_in * order.company.can_deposit, held_deposit)
    else:
        tracked_returned = order.cans_returned - previous
        if tracked_returned > held_cans:
            raise RuleError(f'{order.customer.name} holds only {held_cans} can{"" if held_cans == 1 else "s"}. '
                            'Correct the number of empty cans first.')
        previous_used = previous
        cans_in, cans_out, deposit = order.cans_returned, order.cans_out, order.deposit
    if previous_used:
        CanEntry.objects.create(company_id=order.company_id, customer_id=order.customer_id, order=None,
                                at=when, cans_out=previous_used, cans_in=0, deposit=ZERO,
                                note=f'Previous untracked cans (Order {order.number})', created_by=user)
    if not (cans_out or cans_in or deposit):
        return None
    return CanEntry.objects.create(company_id=order.company_id, customer_id=order.customer_id, order=order,
                                   at=when, cans_out=cans_out, cans_in=cans_in,
                                   deposit=q2(deposit), note=f'Order {order.number}', created_by=user)


def cans_counted(order):
    return CanEntry.objects.filter(order=order).exists()


def adjust_cans(user, customer, cans_in=0, cans_out=0, deposit=ZERO, note=''):
    """Owner only. Cans or deposit outside an order: the cans and deposit a customer already had when the system
    started, empties brought back on their own, or the deposit given back when they stop buying."""
    need(user, 'ledger.add_canentry')
    for value in (cans_in, cans_out):
        if not isinstance(value, int) or value < 0 or value > MAX_CANS:
            raise RuleError('Enter a number of cans between 0 and 1000.')
    deposit = q2(deposit or 0)
    if not (cans_in or cans_out or deposit):
        raise RuleError('Enter the cans or the deposit amount.')
    held = customer_cans(customer)
    # empties already promised back on an open order stay with that order, so they cannot come back here too
    free_cans = held['available_cans']
    if cans_in > free_cans + cans_out:
        promised = held['cans'] - free_cans
        raise RuleError(f'{customer.name} holds {held["cans"]} can{"" if held["cans"] == 1 else "s"}'
                        + (f', {promised} of them already promised back on an open order' if promised else '')
                        + f', so at most {free_cans + cans_out} can come back.')
    if -deposit > held['available_deposit']:
        raise RuleError(f'The deposit free to give back to {customer.name} is only {inr(held["available_deposit"])}.')
    entry = CanEntry.objects.create(company_id=customer.company_id, customer=customer, at=timezone.now(),
                                    cans_in=cans_in, cans_out=cans_out, deposit=deposit, note=' '.join(str(note).split())[:200],
                                    created_by=user)
    audit(user, 'cans_adjusted', 'customer', customer.pk, customer.name, cans_in=cans_in, cans_out=cans_out,
          deposit=str(deposit), note=entry.note)
    return entry


# ── payments ─────────────────────────────────────────────────────────────────────────────────────────────────────────

def receivers(company):
    """Everyone who can receive money: the users (owner, counter staff) and the drivers."""
    users = User.objects.filter(company=company, is_active=True).order_by('-role', 'full_name', 'username')
    drivers = Driver.objects.filter(company=company, is_active=True).order_by('name')
    return ([{'value': f'user:{u.id}', 'label': f'{u.display_name} ({"Owner" if u.is_owner else "Counter"})'} for u in users]
            + [{'value': f'driver:{d.id}', 'label': f'{d.name} (Driver)'} for d in drivers])


def find_receiver(company, key):
    kind, _, raw = str(key or '').partition(':')
    if raw.isdigit():
        if kind == 'user':
            user = User.objects.filter(company=company, pk=int(raw), is_active=True).first()
            if user:
                return user, None
        elif kind == 'driver':
            driver = Driver.objects.filter(company=company, pk=int(raw), is_active=True).first()
            if driver:
                return None, driver
    raise RuleError('Choose who received the money.')


@transaction.atomic
def record_payment(user, customer, amount, mode, receiver, order=None, dispatch=None, reference='', note='', at=None):
    """Money received. Never more than what is still due: on the order, or (without an order) on the customer."""
    need(user, 'ledger.add_payment')
    amount = q2(amount or 0)
    if amount <= 0 or amount > MAX_AMOUNT:
        raise RuleError('Enter the amount received.')
    if mode not in dict(Payment.MODES):
        raise RuleError('Choose how the money was paid.')
    if order is not None:
        if order.customer_id != customer.id:
            raise RuleError('That order belongs to another customer.')
        order = SalesOrder.objects.select_for_update().get(pk=order.pk)      # two tablets cannot both take the last rupee
        if order.status == O.CANCELLED:
            raise RuleError('This order is cancelled.')
        balance = order_balance(order)
        if balance <= 0:
            raise RuleError('Nothing is due on this order — it is fully paid.')
        if amount > balance:
            raise RuleError(f'Only {inr(balance)} is still due on order {order.number}. Enter that or less.')
    else:
        due = customer_due(customer)
        if due <= 0:
            raise RuleError(f'{customer.name} has nothing due.')
        if amount > due:
            raise RuleError(f'{customer.name} owes only {inr(due)}. Enter that or less.')
    when = at or timezone.now()
    if when > timezone.now() + timedelta(minutes=5):
        raise RuleError('The payment time cannot be in the future.')
    by_user, by_driver = find_receiver(user.company, receiver)
    to_owner = bool(by_user and by_user.is_owner)
    payment = Payment.objects.create(
        company_id=customer.company_id, customer=customer, order=order, dispatch=dispatch, received_at=when, amount=amount,
        mode=mode, received_by_user=by_user, received_by_driver=by_driver, reference=' '.join(str(reference).split())[:60],
        note=' '.join(str(note).split())[:200], to_owner=to_owner, settled=amount if to_owner else ZERO,
        handed_over=to_owner, handed_over_at=when if to_owner else None, handed_over_by=by_user if to_owner else None,
        created_by=user)
    if not to_owner:
        settle(user.company, by_user, by_driver, user)  # someone who handed over more than was recorded: set against it
    from apps.sales.services import release_waiting
    release_waiting(user, customer)                     # paid back within the credit limit: waiting orders go ahead
    return payment


def paying_order(customer):
    """The customer's bills in the order money collected with a delivery pays them: oldest first (orders not billed
    yet and cancelled ones are not bills). record_collection pays them in this order; the trip screen works the same
    way (logistics.views.customer_bills)."""
    return (SalesOrder.objects.filter(customer=customer).exclude(status__in=[O.CONFIRMED, O.CANCELLED])
            .order_by('order_date', 'id'))


def record_collection(user, order, amount, mode, receiver, dispatch=None, reference='', at=None):
    """Money collected from a customer when an order is delivered — the delivery sheet's PAID, which may also clear old
    dues (its TOTAL = this order + the customer's other bills). It pays this order first, then the customer's oldest
    unpaid bills, each as its own payment entry, so every bill shows what is still due on it. Never more than this
    order's balance or, if more, what the customer owes in total."""
    need(user, 'ledger.add_payment')
    amount = q2(amount or 0)
    if amount <= 0 or amount > MAX_AMOUNT:
        raise RuleError('Enter the amount received.')
    customer = order.customer
    this_order = max(order_balance(order), ZERO)
    most = max(customer_due(customer), this_order)
    if most <= 0:
        raise RuleError(f'{customer.name} has nothing due.')
    if amount > most:
        raise RuleError(f'{customer.name} owes {inr(most)} in all. Enter that or less.')
    parts, left = [], amount
    if this_order > 0:
        parts.append((order, min(left, this_order)))
        left -= parts[-1][1]
    if left > 0:
        for bill in paying_order(customer).exclude(pk=order.pk):
            balance = order_balance(bill)
            if balance > 0:
                parts.append((bill, min(left, balance)))
                left -= parts[-1][1]
                if left <= 0:
                    break
    if left > 0:            # cannot happen while `most` is right; never leave money unrecorded
        raise RuleError(f'{customer.name} owes {inr(amount - left)} on bills. Enter that or less.')
    return [record_payment(user, customer, piece, mode, receiver, order=bill, dispatch=dispatch, reference=reference,
                           note='' if bill.pk == order.pk else f'Collected with {order.number}', at=at)
            for bill, piece in parts]


def void_payment(user, payment, reason):
    need(user, 'ledger.void_payment')
    reason = ' '.join(str(reason or '').split())
    if len(reason) < 3:
        raise RuleError('Please write the reason.')
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.voided:
            raise RuleError('This payment entry is already cancelled.')
        payment.voided = True
        payment.void_reason = reason[:200]
        payment.voided_at = timezone.now()
        payment.voided_by = user
        payment.save()
        if not payment.to_owner:                       # the person now holds less
            settle(payment.company, payment.received_by_user, payment.received_by_driver, user)
    audit(user, 'payment_voided', 'payment', payment.pk, f'{payment.customer.name} ₹{payment.amount}', reason=reason)
    return payment


def live_payments(company):
    return Payment.objects.filter(company=company, voided=False)


# ── money with staff ─────────────────────────────────────────────────────────────────────────────────────────────────
# What a counter person or driver holds =
#     what they collected (live payments not received by the owner himself)
#   − what they handed over to the owner
#   − what they paid out (expenses they paid — from their collection or their own pocket)
#   + what the owner paid back to them
# Below zero = the business owes them (they paid from their own pocket, or a payment was cancelled after the money was
# handed over). Their next collections clear it first, or the owner pays them back.

def find_holder(company, key, allow_owner=True, lock=False):
    """The counter person (user:ID) or driver (driver:ID) whose collected money this is → (user, None) or (None, driver).
    A switched-off login or driver still counts: they may still hold money."""
    kind, _, raw = str(key or '').partition(':')
    model = {'user': User, 'driver': Driver}.get(kind)
    person = None
    if model is not None and raw.isdigit():
        found = model.objects.filter(company=company, pk=int(raw))
        person = (found.select_for_update() if lock else found).first()
    if person is None:
        raise RuleError('Choose the person.')
    if kind == 'driver':
        return None, person
    if person.is_owner and not allow_owner:
        raise RuleError("What the owner holds is office cash. Choose \"Office cash\" instead.")
    return person, None


def holder_label(user, driver):
    return user.display_name if user else f'{driver.name} (driver)'


def _lock_holder(user, driver):
    """One change at a time to a person's money (two tablets cannot both spend the last rupee)."""
    model, pk = (User, user.pk) if user else (Driver, driver.pk)
    list(model.objects.select_for_update().filter(pk=pk).values_list('pk', flat=True))


def _collected(company, user, driver):
    return Payment.objects.filter(company=company, voided=False, to_owner=False, received_by_user=user,
                                  received_by_driver=driver)


def _handed(company, user, driver, kind=HandOver.TO_OWNER):
    return HandOver.objects.filter(company=company, voided=False, kind=kind, holder_user=user, holder_driver=driver)


def _spent(company, user, driver):
    return Expense.objects.filter(company=company, voided=False, paid_from=Expense.STAFF, holder_user=user,
                                  holder_driver=driver)


def _total(qs):
    return qs.aggregate(total=Sum('amount'))['total'] or ZERO


def holder_money(company, user, driver):
    collected, handed, spent, paid_back = (
        _total(_collected(company, user, driver)), _total(_handed(company, user, driver)),
        _total(_spent(company, user, driver)), _total(_handed(company, user, driver, HandOver.PAID_BACK)))
    return {'collected': collected, 'handed_over': handed, 'spent': spent, 'paid_back': paid_back,
            'balance': collected - handed - spent + paid_back}


def settle(company, user, driver, by):
    """Spreads what the person handed over and paid out across their receipts, oldest first, so each payment says how
    much of it is accounted for (`settled`) and whether all of it is (`handed_over`). Called after every change to
    the person's money; only the receipts whose figure changes are written."""
    _lock_holder(user, driver)
    money = holder_money(company, user, driver)
    live = _collected(company, user, driver)
    # what of their collections is accounted for: handed over or paid out, less what the owner gave back for it
    target = min(max(money['handed_over'] + money['spent'] - money['paid_back'], ZERO), money['collected'])
    gap = target - (live.aggregate(total=Sum('settled'))['total'] or ZERO)
    changed = []
    if gap > 0:                                      # more is accounted for: settle the oldest open receipts
        for payment in live.filter(settled__lt=F('amount')).order_by('received_at', 'id'):
            step = min(gap, payment.amount - payment.settled)
            payment.settled += step
            gap -= step
            changed.append(payment)
            if gap <= 0:
                break
    elif gap < 0:                                    # less (a hand-over or expense cancelled): reopen the newest
        for payment in live.filter(settled__gt=0).order_by('-received_at', '-id'):
            step = min(-gap, payment.settled)
            payment.settled -= step
            gap += step
            changed.append(payment)
            if gap >= 0:
                break
    now = timezone.now()
    for payment in changed:
        full = payment.settled == payment.amount
        if full != payment.handed_over:
            payment.handed_over, payment.handed_over_at, payment.handed_over_by = full, now if full else None, by if full else None
    if changed:
        Payment.objects.bulk_update(changed, ['settled', 'handed_over', 'handed_over_at', 'handed_over_by'])
    return money


def with_staff(company):
    """Everyone who holds collected money or is owed money (paid from their own pocket), most held first."""
    people = {}

    def row(user_id, driver_id):
        key = f'user:{user_id}' if user_id else f'driver:{driver_id}'
        return people.setdefault(key, {'receiver': key, 'user': user_id, 'driver': driver_id, 'collected': ZERO,
                                       'handed_over': ZERO, 'spent': ZERO, 'paid_back': ZERO, 'count': 0,
                                       'cash': ZERO, 'upi': ZERO})

    open_part = F('amount') - F('settled')
    for r in (Payment.objects.filter(company=company, voided=False, to_owner=False).order_by()
              .values('received_by_user', 'received_by_driver')
              .annotate(total=Sum('amount'), count=Count('id', filter=Q(settled__lt=F('amount'))),
                        cash=Sum(open_part, filter=Q(mode=Payment.CASH)), upi=Sum(open_part, filter=Q(mode=Payment.UPI)))):
        person = row(r['received_by_user'], r['received_by_driver'])
        person.update(collected=r['total'], count=r['count'], cash=r['cash'] or ZERO, upi=r['upi'] or ZERO)
    for qs, field in ((HandOver.objects.filter(company=company, voided=False, kind=HandOver.TO_OWNER), 'handed_over'),
                      (HandOver.objects.filter(company=company, voided=False, kind=HandOver.PAID_BACK), 'paid_back'),
                      (Expense.objects.filter(company=company, voided=False, paid_from=Expense.STAFF), 'spent')):
        for r in qs.order_by().values('holder_user', 'holder_driver').annotate(total=Sum('amount')):
            row(r['holder_user'], r['holder_driver'])[field] = r['total']
    users = {pk: full_name or username for pk, full_name, username in
             User.objects.filter(pk__in=[p['user'] for p in people.values() if p['user']])
             .values_list('pk', 'full_name', 'username')}
    drivers = dict(Driver.objects.filter(pk__in=[p['driver'] for p in people.values() if p['driver']])
                   .values_list('pk', 'name'))
    out = []
    for p in people.values():
        balance = p['collected'] - p['handed_over'] - p['spent'] + p['paid_back']
        if balance == 0:
            continue
        name = users.get(p['user']) if p['user'] else f'{drivers.get(p["driver"])} (driver)'
        out.append({'receiver': p['receiver'], 'name': name, 'amount': balance, 'count': p['count'], 'cash': p['cash'],
                    'upi': p['upi'], 'collected': p['collected'], 'handed_over': p['handed_over'], 'spent': p['spent'],
                    'paid_back': p['paid_back']})
    return sorted(out, key=lambda r: (-r['amount'], r['name']))


def staff_money_totals(company):
    """For Home: what is still out with staff and drivers, and what the business owes them (paid from own pocket)."""
    rows = with_staff(company)
    return {'with_staff': sum((r['amount'] for r in rows if r['amount'] > 0), ZERO),
            'owed_to_staff': sum((-r['amount'] for r in rows if r['amount'] < 0), ZERO)}


def hand_over(user, receiver, amount=None, note=''):
    """The owner received money from a counter person or driver: all they hold (no amount), or part of it."""
    need(user, 'ledger.hand_over_payment')
    by_user, by_driver = find_holder(user.company, receiver)
    name = holder_label(by_user, by_driver)
    with transaction.atomic():
        _lock_holder(by_user, by_driver)
        held = holder_money(user.company, by_user, by_driver)['balance']
        if held <= 0:
            raise RuleError(f'{name} holds no collected money now.')
        amount = held if amount in (None, '') else q2(amount)
        if amount <= 0 or amount > MAX_AMOUNT:
            raise RuleError('Enter the amount handed over.')
        if amount > held:
            raise RuleError(f'{name} holds only {inr(held)}. Enter that or less.')
        open_before = _collected(user.company, by_user, by_driver).filter(handed_over=False).count()
        entry = HandOver.objects.create(company_id=user.company_id, holder_user=by_user, holder_driver=by_driver,
                                        at=timezone.now(), amount=amount, received_by=user, note=clean_text(note)[:200],
                                        created_by=user)
        settle(user.company, by_user, by_driver, user)
        cleared = open_before - _collected(user.company, by_user, by_driver).filter(handed_over=False).count()
    audit(user, 'money_handed_over', 'handover', entry.pk, name, amount=str(amount), still_held=str(held - amount),
          note=entry.note)
    return entry, held - amount, cleared


def pay_back(user, receiver, amount=None, note=''):
    """The owner gives back to a counter person or driver what they paid from their own pocket: all of it (no amount),
    or part of it. Never more than the business owes them."""
    need(user, 'ledger.hand_over_payment')
    by_user, by_driver = find_holder(user.company, receiver)
    name = holder_label(by_user, by_driver)
    with transaction.atomic():
        _lock_holder(by_user, by_driver)
        owed = -holder_money(user.company, by_user, by_driver)['balance']
        if owed <= 0:
            raise RuleError(f'You owe {name} nothing now.')
        amount = owed if amount in (None, '') else q2(amount)
        if amount <= 0 or amount > MAX_AMOUNT:
            raise RuleError('Enter the amount paid back.')
        if amount > owed:
            raise RuleError(f'You owe {name} only {inr(owed)}. Enter that or less.')
        entry = HandOver.objects.create(company_id=user.company_id, kind=HandOver.PAID_BACK, holder_user=by_user,
                                        holder_driver=by_driver, at=timezone.now(), amount=amount, received_by=user,
                                        note=clean_text(note)[:200], created_by=user)
        settle(user.company, by_user, by_driver, user)
    audit(user, 'money_paid_back', 'handover', entry.pk, name, amount=str(amount), still_owed=str(owed - amount),
          note=entry.note)
    return entry, owed - amount


def void_hand_over(user, entry, reason):
    """A hand-over or pay-back entered by mistake: cancelled (never deleted) — the person's balance goes back."""
    need(user, 'ledger.hand_over_payment')
    reason = clean_text(reason)
    if len(reason) < 3:
        raise RuleError('Please write the reason.')
    with transaction.atomic():
        entry = HandOver.objects.select_for_update().get(pk=entry.pk)
        if entry.voided:
            raise RuleError('This entry is already cancelled.')
        entry.voided, entry.void_reason, entry.voided_at, entry.voided_by = True, reason[:200], timezone.now(), user
        entry.save(update_fields=['voided', 'void_reason', 'voided_at', 'voided_by', 'updated_at'])
        settle(entry.company, entry.holder_user, entry.holder_driver, user)
    audit(user, 'handover_voided', 'handover', entry.pk, f'{entry.holder_name} ₹{entry.amount}', reason=reason,
          kind=entry.get_kind_display())
    return entry


def _local(moment):
    return timezone.localtime(moment).replace(tzinfo=None)


def statement(company, key, date_from, date_to):
    """A person's money like a passbook: what came in (payments they received, money the owner paid back to them),
    what went out (hand-overs to the owner, expenses they paid) and the balance after each line, for the period, with
    the balance before it. Below zero = the business owes them."""
    user, driver = find_holder(company, key)
    received = _collected(company, user, driver).select_related('customer', 'order')
    handed = _handed(company, user, driver).select_related('received_by')
    given = _handed(company, user, driver, HandOver.PAID_BACK).select_related('received_by')
    spent = _spent(company, user, driver).select_related('category')
    opening = (_total(received.filter(received_at__date__lt=date_from)) - _total(handed.filter(at__date__lt=date_from))
               - _total(spent.filter(spent_on__lt=date_from)) + _total(given.filter(at__date__lt=date_from)))
    lines = []
    for p in received.filter(received_at__date__range=(date_from, date_to)):
        lines.append((_local(p.received_at), 'received', p.pk, f'{p.customer.name}'
                      + (f' — {p.order.number}' if p.order else '') + f' ({p.get_mode_display()})', p.amount, ZERO))
    for h in handed.filter(at__date__range=(date_from, date_to)):
        lines.append((_local(h.at), 'handed_over', h.pk, f'Handed over to {h.received_by.display_name}'
                      + (f' — {h.note}' if h.note else ''), ZERO, h.amount))
    for g in given.filter(at__date__range=(date_from, date_to)):
        lines.append((_local(g.at), 'paid_back', g.pk, f'Paid back by {g.received_by.display_name}'
                      + (f' — {g.note}' if g.note else ''), g.amount, ZERO))
    for e in spent.filter(spent_on__range=(date_from, date_to)):
        lines.append((datetime.combine(e.spent_on, _local(e.created_at).time()), 'expense', e.pk,
                      f'Paid {e.paid_to} — {e.category.name} ({e.number})', ZERO, e.amount))
    lines.sort(key=lambda line: line[0])
    balance, rows = opening, []
    for at, kind, pk, text, money_in, money_out in lines:      # pk: of the payment / hand-over / expense
        balance += money_in - money_out
        rows.append({'at': at.strftime('%Y-%m-%dT%H:%M'), 'kind': kind, 'id': pk, 'text': text, 'in': money_in,
                     'out': money_out, 'balance': balance})
    return {'holder': key, 'name': holder_label(user, driver), 'date_from': date_from, 'date_to': date_to,
            'opening': opening, 'rows': rows, 'closing': balance,
            'totals': {'in': sum((r['in'] for r in rows), ZERO), 'out': sum((r['out'] for r in rows), ZERO)}}


# ── expenses ─────────────────────────────────────────────────────────────────────────────────────────────────────────

DEFAULT_CATEGORIES = ['Diesel / fuel', 'Vehicle repair', 'Vendor / supplies', 'Packing material', 'Salary advance',
                      'Rent', 'Electricity', 'Tea & small expenses', 'Other']
MAX_CATEGORIES = 60
EXPENSE_DAYS_BACK = 366


def ensure_categories(company):
    """Every company starts with the usual categories (made the first time the expense book is opened)."""
    if not ExpenseCategory.objects.filter(company=company).exists():
        ExpenseCategory.objects.bulk_create([ExpenseCategory(company=company, name=name) for name in DEFAULT_CATEGORIES],
                                            ignore_conflicts=True)


def category_name(company, name, exclude=None):
    name = clean_text(name)[:60]
    if len(name) < 2:
        raise RuleError('Write the category name.')
    same = ExpenseCategory.objects.filter(company=company, name__iexact=name)
    if exclude is not None:
        same = same.exclude(pk=exclude.pk)
    if same.exists():
        raise RuleError(f'There is already a category called "{name}".')
    return name


def add_category(user, name):
    name = category_name(user.company, name)
    if ExpenseCategory.objects.filter(company=user.company).count() >= MAX_CATEGORIES:
        raise RuleError(f'You can have at most {MAX_CATEGORIES} categories. Switch off or rename one that is not used.')
    category = ExpenseCategory.objects.create(company=user.company, name=name)
    audit(user, 'expense_category_added', 'expense_category', category.pk, name)
    return category


def change_category(user, category, name=None, is_active=None):
    changed = []
    if name is not None and clean_text(name) != category.name:
        category.name = category_name(user.company, name, exclude=category)
        changed.append('name')
    if is_active is not None and bool(is_active) != category.is_active:
        category.is_active = bool(is_active)
        changed.append('is_active')
    if changed:
        category.save(update_fields=changed + ['updated_at'])
        audit(user, 'expense_category_changed', 'expense_category', category.pk, category.name,
              active=category.is_active)
    return category


def may_see_all_expenses(user):
    return can(user, 'ledger.view_expense')


def expense_holders(user):
    """Who this login may record as having paid an expense, with what each holds now (below zero = owed to them):
    everyone (the owner, or with "record what someone else paid"), else only themselves (counter staff)."""
    company = user.company
    held = {r['receiver']: r['amount'] for r in with_staff(company)}
    if can(user, 'ledger.pay_from_others'):
        users = list(User.objects.filter(company=company).exclude(role=OWNER).order_by('full_name', 'username'))
        drivers = list(Driver.objects.filter(company=company).order_by('name'))
    elif not is_owner(user):
        users, drivers = [user], []
    else:
        users, drivers = [], []
    out = []
    for u in users:
        key = f'user:{u.pk}'
        if u.is_active or held.get(key):
            out.append({'value': key, 'label': f'{u.display_name} (Counter)', 'balance': held.get(key, ZERO)})
    for d in drivers:
        key = f'driver:{d.pk}'
        if d.is_active or held.get(key):
            out.append({'value': key, 'label': f'{d.name} (Driver)', 'balance': held.get(key, ZERO)})
    return out


@transaction.atomic
def record_expense(user, spent_on, amount, category, paid_to, paid_from, holder='', reference='', note='', bill=''):
    """Money spent. Paid by a staff member or driver, it comes off what they hold — and if it is more than they hold,
    the rest came from their own pocket and the business owes it to them (their balance goes below zero)."""
    need(user, 'ledger.add_expense')
    company = user.company
    amount = q2(amount or 0)
    if amount <= 0 or amount > MAX_AMOUNT:
        raise RuleError('Enter the amount spent.')
    today = timezone.localdate()
    if spent_on > today:
        raise RuleError('The expense date cannot be in the future.')
    if spent_on < today - timedelta(days=EXPENSE_DAYS_BACK):
        raise RuleError('Enter an expense date within the last year.')
    if category.company_id != company.pk or not category.is_active:
        raise RuleError('Choose what the money was spent on.')
    paid_to = clean_text(paid_to)[:100]
    if len(paid_to) < 2:
        raise RuleError('Write who was paid (the vendor, shop or person).')
    if paid_from not in dict(Expense.PAID_FROM):
        raise RuleError('Choose where the money came from.')
    by_user = by_driver = None
    if paid_from == Expense.STAFF:
        by_user, by_driver = find_holder(company, holder, allow_owner=False, lock=True)
        if by_driver is not None or by_user.pk != user.pk:
            need(user, 'ledger.pay_from_others')
    expense = Expense.objects.create(
        company=company, number=next_document_number(company, 'expense', 'EXP', spent_on), spent_on=spent_on,
        amount=amount, category=category, paid_to=paid_to, paid_from=paid_from, holder_user=by_user,
        holder_driver=by_driver, reference=clean_text(reference)[:60], note=clean_text(note)[:200], bill=bill or '',
        created_by=user)
    if paid_from == Expense.STAFF:
        settle(company, by_user, by_driver, user)
    audit(user, 'expense_added', 'expense', expense.pk, f'{expense.number} ₹{amount}', paid_to=paid_to,
          category=category.name, paid_from=expense.get_paid_from_display(),
          **({'holder': holder_label(by_user, by_driver)} if paid_from == Expense.STAFF else {}))
    return expense


def void_expense(user, expense, reason):
    """An expense entered by mistake: cancelled (never deleted). Paid by a staff member or driver, their balance goes
    back (they hold it again, or are owed that much less)."""
    need(user, 'ledger.void_expense')
    reason = clean_text(reason)
    if len(reason) < 3:
        raise RuleError('Please write the reason.')
    with transaction.atomic():
        expense = Expense.objects.select_for_update().get(pk=expense.pk)
        if expense.voided:
            raise RuleError('This expense is already cancelled.')
        expense.voided, expense.void_reason, expense.voided_at, expense.voided_by = True, reason[:200], timezone.now(), user
        expense.save(update_fields=['voided', 'void_reason', 'voided_at', 'voided_by', 'updated_at'])
        if expense.paid_from == Expense.STAFF:
            settle(expense.company, expense.holder_user, expense.holder_driver, user)
    audit(user, 'expense_voided', 'expense', expense.pk, f'{expense.number} ₹{expense.amount}', reason=reason)
    return expense


def expense_summary(expenses):
    """Totals of live expenses: all, by category and by where the money came from."""
    live = expenses.filter(voided=False).order_by()
    by_category = [{'category': r['category__name'], 'amount': r['total'], 'count': r['count']}
                   for r in live.values('category__name').annotate(total=Sum('amount'), count=Count('id'))
                   .order_by('-total')]
    labels = dict(Expense.PAID_FROM)
    by_source = [{'paid_from': r['paid_from'], 'label': labels[r['paid_from']], 'amount': r['total']}
                 for r in live.values('paid_from').annotate(total=Sum('amount')).order_by('-total')]
    return {'total': _total(live), 'count': live.count(), 'by_category': by_category, 'by_source': by_source}


def order_paid(order):
    return live_payments_for(order).aggregate(total=Sum('amount'))['total'] or ZERO


def order_balance(order):
    """Bill + can deposit − paid."""
    return order.total + order.deposit - order_paid(order)


def live_payments_for(order):
    return Payment.objects.filter(order=order, voided=False)


def customer_exposure(customer, exclude_order=None):
    """What the customer owes or has on order — every order not cancelled (bill + can deposit), less every payment.
    The credit limit is checked against this. `exclude_order` leaves that order's bill out (its payments stay in), for
    the order screen while that order is being changed."""
    orders = SalesOrder.objects.filter(customer=customer).exclude(status=O.CANCELLED)
    if exclude_order is not None and exclude_order.pk:
        orders = orders.exclude(pk=exclude_order.pk)
    billed = orders.aggregate(total=Sum('total'), deposit=Sum('deposit'))
    paid = Payment.objects.filter(customer=customer, voided=False).aggregate(total=Sum('amount'))['total'] or ZERO
    return (billed['total'] or ZERO) + (billed['deposit'] or ZERO) - paid


def customer_balance(customer):
    """The customer's money, worked out order by order, so that money paid in advance for an order that is not billed
    yet is kept for that order and never hides an unpaid bill:

      unpaid_bills  what billed orders still owe (bill + can deposit − paid on them), the ones still owing
      paid_extra    the customer's credit: paid over a bill, paid on a cancelled order, paid on no order, or paid over
                    the value of an order not billed yet
      advance       paid towards orders not billed yet, up to their value (kept for those orders)
      on_order      what orders not billed yet add once billed, after their advance
      due           unpaid_bills − paid_extra (below zero = the customer is in credit)

    due + on_order = customer_exposure, the figure the credit limit is checked against. The customer list and the dues
    report work `due` out the same way in SQL (masters.views.with_balances); a test keeps the two equal."""
    paid = {}
    for order_id, amount in (Payment.objects.filter(customer=customer, voided=False).order_by().values('order')
                             .annotate(s=Sum('amount')).values_list('order', 's')):
        paid[order_id] = amount
    unpaid = extra = advance = on_order = ZERO
    for order in SalesOrder.objects.filter(customer=customer).only('id', 'status', 'total', 'deposit'):
        on_it = paid.pop(order.id, ZERO)
        if order.status == O.CANCELLED:
            extra += on_it
            continue
        value = order.total + order.deposit
        if order.status == O.CONFIRMED:                 # not billed yet: what is paid on it is an advance for it
            held = min(on_it, max(value, ZERO))
            advance += held
            extra += on_it - held
            on_order += value - held
        elif value - on_it > 0:
            unpaid += value - on_it
        else:
            extra += on_it - value
    extra += sum(paid.values(), ZERO)                   # paid on no order (or on an order since moved to another customer)
    return {'due': unpaid - extra, 'unpaid_bills': unpaid, 'paid_extra': extra, 'advance': advance, 'on_order': on_order}


def customer_due(customer):
    """What the customer still owes now (below zero = in credit). See customer_balance."""
    return customer_balance(customer)['due']
