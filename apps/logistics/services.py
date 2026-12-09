# apps/logistics/services.py — send orders out on a trip (one order, or many at once by area), record what happened at
# each stop (one by one, or the whole trip from the driver's delivery sheet), and the challan and sheet helpers.
from datetime import timedelta

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.sales.cans import cans_for, in_cans, packs_text
from apps.sales.models import SalesOrder
from apps.sales.services import issue_invoice, lock
from core.exceptions import RuleError
from core.money import ZERO, inr
from core.numbering import next_document_number
from core.permissions import need

from .models import Dispatch, Trip

O = SalesOrder
DROP_FIELDS = ('shop', 'label', 'receiver_name', 'receiver_mobile', 'address', 'landmark', 'area', 'map_link')
TRIP_PREFIX = 'DS'          # delivery sheet: DS/26-27/0001
MAX_STOPS = 60              # orders on one trip (the sheet stays readable)


def _not_future(moment, what):
    if moment > timezone.now() + timedelta(minutes=5):      # a few minutes' grace for tablet clocks
        raise RuleError(f'The {what} cannot be in the future.')
    return moment


def _new_trip(user, driver, vehicle=None, vehicle_number='', dispatched_at=None, instructions='', temperature=None):
    """A vehicle going out: its driver, vehicle and delivery sheet number. Call inside the transaction that adds its stops."""
    if not driver.is_active:
        raise RuleError(f'{driver.name} is switched off. Choose another driver.')
    if vehicle is not None and not vehicle.is_active:
        raise RuleError(f'Vehicle {vehicle.number} is switched off. Choose another vehicle.')
    company = user.company
    when = _not_future(dispatched_at or timezone.now(), 'dispatch time')
    day = timezone.localdate(when)
    return Trip.objects.create(
        company=company, number=next_document_number(company, 'trip', TRIP_PREFIX, day), trip_date=day,
        dispatched_at=when, driver=driver, vehicle=vehicle, vehicle_number=vehicle.number if vehicle else vehicle_number,
        instructions=instructions, temperature=temperature, created_by=user)


def _sheet_balances(trip):
    """The delivery sheet's money columns, kept as they are when the trip goes out: the bill (+ can deposit), what was
    paid on it already, and — on the customer's first line — what the customer owes on other bills (P. BAL)."""
    from apps.ledger.services import customer_due, order_balance, order_paid
    stops = list(trip.stops.select_related('order__customer').order_by('stop_no', 'id'))
    first_line = {}
    for stop in stops:
        first_line.setdefault(stop.order.customer_id, stop.pk)
    for stop in stops:
        order = stop.order
        stop.bill_amount = order.total + order.deposit
        stop.paid_before = order_paid(order)
        if first_line[order.customer_id] == stop.pk:
            on_trip = sum((order_balance(s.order) for s in stops if s.order.customer_id == order.customer_id), ZERO)
            stop.previous_balance = customer_due(order.customer) - on_trip
        else:
            stop.previous_balance = ZERO
        stop.save(update_fields=['bill_amount', 'paid_before', 'previous_balance'])


def dispatch_order(user, order, driver, vehicle=None, vehicle_number='', dispatched_at=None, drop=None,
                   instructions='', cash_to_collect=None, temperature=None, trip=None, stop_no=1, collect_balance=False):
    """Confirmed / Invoiced / Not delivered → Out for delivery. Issues the invoice first if there is none yet, gives
    the challan its number on the order's first attempt, and copies the drop details onto this stop. Without `trip` the
    order goes out alone on a trip of its own; dispatch_orders passes the trip it is filling. `collect_balance`: the
    driver collects whatever is still due on the order."""
    from apps.ledger.services import order_balance
    with transaction.atomic():
        order = lock(order)
        if order.status not in (O.CONFIRMED, O.INVOICED, O.NOT_DELIVERED):
            raise RuleError(f'This order is {order.get_status_display().lower()} and cannot be dispatched.')
        alone = trip is None
        if alone:
            trip = _new_trip(user, driver, vehicle, vehicle_number, dispatched_at, instructions, temperature)

        issue_invoice(user, order)              # nothing happens if the invoice is already issued
        order.refresh_from_db()
        balance = order_balance(order)
        if collect_balance:
            cash_to_collect = balance if balance > 0 else None
        elif cash_to_collect and cash_to_collect > balance:
            raise RuleError(f'Only {inr(balance)} is still due on this order. The driver cannot collect more.')
        company = order.company

        if not order.challan_number:
            order.challan_number = next_document_number(company, 'challan', company.prefix_challan, trip.trip_date)
        trip_no = (order.dispatches.aggregate(n=Max('trip_no'))['n'] or 0) + 1

        address = order.delivery_address
        details = address.drop_details() if address else {
            'shop': order.customer.name, 'label': '', 'receiver_name': order.customer.contact_person,
            'receiver_mobile': order.customer.mobile, 'address': order.customer.billing_address,
            'landmark': '', 'area': '', 'map_link': ''}
        for field, value in (drop or {}).items():   # changed for this trip only
            if field in DROP_FIELDS and value is not None:
                details[field] = value
        if not details.get('address'):
            raise RuleError('The drop address is empty.')

        items = [{'name': l.product.name, 'quantity': qty(l.quantity), 'unit': l.unit,
                  'cans': cans_for(l.quantity) if in_cans(l.product) else 0,
                  'packs': packs_text(l.quantity) if in_cans(l.product) else ''}
                 for l in order.lines.select_related('product')]
        stop = Dispatch.objects.create(
            company=company, order=order, trip=trip, stop_no=stop_no, trip_no=trip_no, driver=trip.driver,
            vehicle=trip.vehicle, vehicle_number=trip.vehicle_number, dispatched_at=trip.dispatched_at,
            trip_date=trip.trip_date, drop=details, items=items, area=details.get('area', ''), instructions=instructions,
            cash_to_collect=cash_to_collect, temperature=temperature, created_by=user,
        )
        order.status = O.OUT
        order.delivery_type = O.DELIVERY
        order.save()
        if alone:
            _sheet_balances(trip)
    return stop


def dispatch_orders(user, orders, driver, vehicle=None, vehicle_number='', dispatched_at=None, instructions='',
                    temperature=None, collect=True):
    """Many orders on one trip — one vehicle, one driver, one delivery sheet (the client sends about 20 at a time, by
    area). Each order goes out as in dispatch_order (invoice issued if needed, challan numbered); the stops are sorted
    by area, then customer. With `collect` the driver collects what is still due on each order. All or nothing: if one
    order cannot go, none go, and the message names it."""
    if not orders:
        raise RuleError('Choose the orders to send.')
    if len(orders) > MAX_STOPS:
        raise RuleError(f'One trip takes at most {MAX_STOPS} orders. Send the rest on another trip.')
    if len({o.pk for o in orders}) != len(orders):
        raise RuleError('An order is chosen twice.')

    def place(order):
        area = order.delivery_address.area if order.delivery_address else ''
        return (area.lower(), order.customer.name.lower(), order.pk)

    with transaction.atomic():
        trip = _new_trip(user, driver, vehicle, vehicle_number, dispatched_at, instructions, temperature)
        for n, order in enumerate(sorted(orders, key=place), start=1):
            try:
                dispatch_order(user, order, driver, instructions=instructions, temperature=temperature, trip=trip,
                               stop_no=n, collect_balance=collect)
            except RuleError as e:
                raise RuleError(f'{order.number} ({order.customer.name}): {e.detail}') from None
        _sheet_balances(trip)
    return trip


def record_delivery(user, order, delivered, received_by='', delivered_at=None, signed_challan_received=False,
                    cans_returned=None, previous_cans=None, payment=None, fail_reason='', fail_note=''):
    """Out for delivery → Delivered (who received it, empty cans the driver brought back, money collected) or
    Not delivered (with the reason)."""
    from apps.ledger import services as ledger
    if delivered and payment:
        need(user, 'ledger.add_payment')
    with transaction.atomic():
        order = lock(order)
        if order.status != O.OUT:
            raise RuleError('This order is not out for delivery.')
        trip = Dispatch.objects.select_for_update().get(order=order, outcome=Dispatch.PENDING)
        now = timezone.now()
        if delivered:
            received_by = ' '.join(str(received_by or '').split())
            if not received_by:
                raise RuleError('Write the name of the person who received the goods.')
            when = _not_future(delivered_at or now, 'delivery time')
            # the screens give the time to the minute: the same minute as the dispatch is fine (kept as the dispatch time)
            if when < trip.dispatched_at.replace(second=0, microsecond=0):
                raise RuleError('The delivery time cannot be before the dispatch time.')
            when = max(when, trip.dispatched_at)
            trip.outcome = Dispatch.DELIVERED
            trip.received_by = received_by
            trip.delivered_at = when
            trip.signed_challan_received = bool(signed_challan_received)
            order.status = O.DELIVERED
            order.delivered_at = when
            order.received_by = received_by
            if cans_returned is not None:
                order.cans_returned = cans_returned
            if previous_cans is not None:
                order.previous_cans = previous_cans
            elif cans_returned is not None and order.previous_cans > order.cans_returned:
                order.previous_cans = order.cans_returned
            ledger.settle_order_cans(order)
        else:
            if fail_reason not in dict(Dispatch.FAIL_REASONS):
                raise RuleError('Choose why the delivery failed.')
            fail_note = ' '.join(str(fail_note or '').split())
            if fail_reason == 'other' and not fail_note:
                raise RuleError('Write what happened.')
            trip.outcome = Dispatch.NOT_DELIVERED
            trip.fail_reason = fail_reason
            trip.fail_note = fail_note
            order.status = O.NOT_DELIVERED
        trip.recorded_by = user
        trip.recorded_at = now
        trip.save()
        order.save()
        if delivered:
            ledger.post_order_cans(user, order, at=order.delivered_at)
            if payment:
                receiver = payment.get('received_by') or f'driver:{trip.driver_id}'
                ledger.record_payment(user, order.customer, payment['amount'], payment['mode'], receiver, order=order,
                                      dispatch=trip, reference=payment.get('reference', ''), at=order.delivered_at)
        if not Dispatch.objects.filter(trip_id=trip.trip_id, outcome=Dispatch.PENDING).exists():
            Trip.objects.filter(pk=trip.trip_id).update(status=Trip.BACK, back_at=now)    # every stop recorded
    return trip


def record_trip_results(user, trip, results):
    """The driver is back with the delivery sheet: what happened at each stop, saved in one go. Each result is
    {stop, delivered, received_by, cans_returned, fail_reason, fail_note, payment: {amount, mode, received_by,
    reference}}. Money collected at a stop pays that order first, then the customer's oldest unpaid bills (the sheet's
    TOTAL includes them). Stops left out stay out for delivery. All or nothing: a wrong line saves nothing, and the
    message names its customer."""
    from apps.ledger import services as ledger
    if not results:
        raise RuleError('Record at least one stop.')
    if any(r.get('delivered') and (r.get('payment') or {}).get('amount') for r in results):
        need(user, 'ledger.add_payment')
    with transaction.atomic():
        trip = Trip.objects.select_for_update().get(pk=trip.pk)
        stops = {s.pk: s for s in trip.stops.select_related('order__customer')}
        seen = set()
        for result in results:
            stop = stops.get(result['stop'])
            if stop is None:
                raise RuleError('That stop is not on this trip.')
            who = f'{stop.order.customer.name} ({stop.order.number})'
            if stop.pk in seen:
                raise RuleError(f'{who} is in the list twice.')
            seen.add(stop.pk)
            if stop.outcome != Dispatch.PENDING:
                raise RuleError(f'{who}: the result is already recorded.')
            delivered = bool(result.get('delivered'))
            received_by = (' '.join(str(result.get('received_by') or '').split())
                           or stop.drop.get('receiver_name') or stop.order.customer.name)
            payment = (result.get('payment') or {}) if delivered else {}
            try:
                record_delivery(user, stop.order, delivered, received_by=received_by,
                                cans_returned=result.get('cans_returned'),
                                previous_cans=result.get('previous_cans'),
                                fail_reason=result.get('fail_reason', ''),
                                fail_note=result.get('fail_note', ''))
                if payment.get('amount'):
                    ledger.record_collection(user, SalesOrder.objects.get(pk=stop.order_id), payment['amount'],
                                             payment.get('mode') or 'cash',
                                             payment.get('received_by') or f'driver:{trip.driver_id}', dispatch=stop,
                                             reference=payment.get('reference', ''))
            except RuleError as e:
                raise RuleError(f'{who}: {e.detail}') from None
    trip.refresh_from_db()
    return trip


def qty(value):
    """Decimal('2.500') → '2.5', Decimal('5.000') → '5'."""
    text = f'{value:f}'
    return text.rstrip('0').rstrip('.') if '.' in text else text


def items_short(order_lines):
    """'Chocolate 5 L, Mango 2.5 L' (order lines with their product loaded)."""
    return ', '.join(f'{l.product.name} {qty(l.quantity)} {l.unit}' for l in order_lines)


def trip_items_short(trip):
    return ', '.join(f'{i["name"]} {i["quantity"]} {i["unit"]}' for i in trip.items)
