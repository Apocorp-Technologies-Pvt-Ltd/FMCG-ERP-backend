# apps/ledger/services.py — can balances, deposits, payments and who holds the money.
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.accounts.models import User
from apps.masters.models import Driver
from apps.sales.models import SalesOrder
from core.exceptions import RuleError
from core.models import audit
from core.money import ZERO, inr, q2
from core.permissions import need

from .models import CanEntry, Payment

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
    open_orders = list(_open_orders(customer, exclude_order).only('cans_out', 'cans_returned', 'deposit'))
    promised_cans = sum(o.cans_returned for o in open_orders)
    promised_deposit = sum((promised_give_back(o, rate) for o in open_orders), ZERO)
    return {
        'cans': cans,
        'deposit': deposit,
        'open_cans_out': sum(o.cans_out for o in open_orders),
        'open_cans_in': promised_cans,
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
    if order.cans_returned > held_cans:
        raise RuleError(f'{order.customer.name} holds only {held_cans} can{"" if held_cans == 1 else "s"}, '
                        f'so {order.cans_returned} empties cannot come back. Correct the number of empty cans.')
    order.deposit = order_deposit(order.cans_out, order.cans_returned, order.company.can_deposit, held_deposit)


def post_order_cans(user, order, at=None, returns_only=False):
    """Counts an order's cans once: when it is delivered / collected (or only the empties, if it is cancelled after
    the customer already handed them over)."""
    if CanEntry.objects.filter(order=order).exists():
        return None
    held_cans, held_deposit = _posted(order.customer)
    if returns_only:
        # a cancelled order: the empties already handed over stay counted (never more than the customer held), and
        # their deposit is owed back — never more than was paid
        cans_in = min(order.cans_returned, held_cans)
        cans_out, deposit = 0, -min(cans_in * order.company.can_deposit, held_deposit)
    else:
        if order.cans_returned > held_cans:
            raise RuleError(f'{order.customer.name} holds only {held_cans} can{"" if held_cans == 1 else "s"}. '
                            'Correct the number of empty cans first.')
        cans_in, cans_out, deposit = order.cans_returned, order.cans_out, order.deposit
    if not (cans_out or cans_in or deposit):
        return None
    return CanEntry.objects.create(company_id=order.company_id, customer_id=order.customer_id, order=order,
                                   at=at or timezone.now(), cans_out=cans_out, cans_in=cans_in,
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
    with_owner = bool(by_user and by_user.is_owner)
    payment = Payment.objects.create(
        company_id=customer.company_id, customer=customer, order=order, dispatch=dispatch, received_at=when, amount=amount,
        mode=mode, received_by_user=by_user, received_by_driver=by_driver, reference=' '.join(str(reference).split())[:60],
        note=' '.join(str(note).split())[:200], handed_over=with_owner, handed_over_at=when if with_owner else None,
        handed_over_by=by_user if with_owner else None, created_by=user)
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
    audit(user, 'payment_voided', 'payment', payment.pk, f'{payment.customer.name} ₹{payment.amount}', reason=reason)
    return payment


def live_payments(company):
    return Payment.objects.filter(company=company, voided=False)


def with_staff(company):
    """Money received by counter staff and drivers that has not reached the owner yet, per person."""
    rows = (live_payments(company).filter(handed_over=False)
            .values('received_by_user', 'received_by_user__full_name', 'received_by_user__username',
                    'received_by_driver', 'received_by_driver__name')
            .annotate(total=Sum('amount'), count=Count('id'),
                      cash=Sum('amount', filter=Q(mode=Payment.CASH)), upi=Sum('amount', filter=Q(mode=Payment.UPI)))
            .order_by('-total'))
    out = []
    for r in rows:
        if r['received_by_user']:
            key, name = f'user:{r["received_by_user"]}', r['received_by_user__full_name'] or r['received_by_user__username']
        else:
            key, name = f'driver:{r["received_by_driver"]}', f'{r["received_by_driver__name"]} (driver)'
        out.append({'receiver': key, 'name': name, 'amount': r['total'], 'count': r['count'],
                    'cash': r['cash'] or ZERO, 'upi': r['upi'] or ZERO})
    return out


def hand_over(user, receiver):
    """The owner received the money a person was holding: mark all of it handed over."""
    need(user, 'ledger.hand_over_payment')
    kind, _, raw = str(receiver or '').partition(':')
    if kind not in ('user', 'driver') or not raw.isdigit():
        raise RuleError('Choose the person who handed over the money.')
    field = 'received_by_user_id' if kind == 'user' else 'received_by_driver_id'
    pending = live_payments(user.company).filter(handed_over=False, **{field: int(raw)})
    with transaction.atomic():
        rows = list(pending.select_for_update())
        if not rows:
            raise RuleError('Nothing is waiting to be handed over for this person.')
        total = sum((p.amount for p in rows), ZERO)
        now = timezone.now()
        Payment.objects.filter(pk__in=[p.pk for p in rows]).update(handed_over=True, handed_over_at=now, handed_over_by=user)
    audit(user, 'money_handed_over', 'payment', receiver, rows[0].receiver_name, amount=str(total), count=len(rows))
    return total, len(rows)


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
