# apps/logistics/views.py — dispatch board, sending orders out (one, or many on a trip), recording deliveries (one, or
# a whole trip), challan print data and the driver's delivery sheet.
import re
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.masters.models import DeliveryAddress, Driver, Vehicle
from apps.masters.serializers import normalise_mobile
from apps.sales.models import SalesOrder
from apps.sales.serializers import OrderDetailSerializer
from apps.sales.views import date_param, order_queryset
from core import plans
from core.api import CompanyPK, clean_text
from core.money import ZERO
from core.permissions import Allowed, can

from . import services
from .challan_pdf import challan_pdf
from .models import Dispatch, Trip
from .sheet import delivery_sheet

O = SalesOrder
CHALLAN_COPIES = ['Customer Copy', 'Office Copy']


class DropSerializer(serializers.Serializer):
    receiver_name = serializers.CharField(max_length=80, required=False, allow_blank=True)
    receiver_mobile = serializers.CharField(max_length=20, required=False, allow_blank=True)
    address = serializers.CharField(required=False, allow_blank=False, max_length=600)
    landmark = serializers.CharField(max_length=120, required=False, allow_blank=True)
    area = serializers.CharField(max_length=60, required=False, allow_blank=True)
    map_link = serializers.URLField(max_length=500, required=False, allow_blank=True)

    def validate_receiver_mobile(self, value):
        return normalise_mobile(value, required=False)

    def validate(self, attrs):
        for key in ('receiver_name', 'landmark', 'area'):
            if key in attrs:
                attrs[key] = clean_text(attrs[key])
        if 'address' in attrs:
            attrs['address'] = attrs['address'].strip()
        return attrs


class TripFieldsSerializer(serializers.Serializer):
    """What a trip needs: the driver, the vehicle (picked, or its number typed), when, instructions, temperature."""
    driver = CompanyPK(Driver)
    vehicle = CompanyPK(Vehicle, required=False, allow_null=True)
    vehicle_number = serializers.CharField(max_length=20, required=False, allow_blank=True)
    dispatched_at = serializers.DateTimeField(required=False, allow_null=True)
    instructions = serializers.CharField(max_length=300, required=False, allow_blank=True)
    temperature = serializers.DecimalField(max_digits=4, decimal_places=1, min_value=Decimal('-40'), max_value=Decimal('40'),
                                           required=False, allow_null=True,
                                           error_messages={'min_value': 'Enter the temperature in °C (between −40 and 40).',
                                                           'max_value': 'Enter the temperature in °C (between −40 and 40).'})

    def validate_vehicle_number(self, value):
        value = re.sub(r'[\s-]', '', value or '').upper()
        if value and not re.fullmatch(r'[A-Z0-9]{4,15}', value):
            raise serializers.ValidationError('Enter the vehicle number, e.g. MH12AB1234.')
        return value

    def validate_instructions(self, value):
        return clean_text(value)


class DispatchWriteSerializer(TripFieldsSerializer):
    """One order going out alone (from the order page), with its own drop changes and cash to collect."""
    delivery_address = CompanyPK(DeliveryAddress, company_path='customer__company', required=False, allow_null=True)
    drop = DropSerializer(required=False)
    cash_to_collect = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False, allow_null=True)


class TripWriteSerializer(TripFieldsSerializer):
    """Many orders on one trip (the dispatch desk)."""
    orders = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False,
                                   max_length=services.MAX_STOPS,
                                   error_messages={'empty': 'Choose the orders to send.',
                                                   'max_length': f'One trip takes at most {services.MAX_STOPS} orders.'})
    collect = serializers.BooleanField(required=False, default=True)     # the driver collects what is due on each


class PaymentInSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False, allow_null=True)
    mode = serializers.ChoiceField(choices=['cash', 'upi', 'bank', 'cheque'], required=False, default='cash')
    received_by = serializers.CharField(max_length=20, required=False, allow_blank=True)
    reference = serializers.CharField(max_length=60, required=False, allow_blank=True)


class DeliveryWriteSerializer(serializers.Serializer):
    delivered = serializers.BooleanField()
    received_by = serializers.CharField(max_length=80, required=False, allow_blank=True)
    delivered_at = serializers.DateTimeField(required=False, allow_null=True)
    signed_challan_received = serializers.BooleanField(required=False, default=False)
    cans_returned = serializers.IntegerField(min_value=0, max_value=1000, required=False, allow_null=True)
    previous_cans = serializers.IntegerField(min_value=0, max_value=1000, required=False, allow_null=True)
    payment = PaymentInSerializer(required=False, allow_null=True)
    fail_reason = serializers.ChoiceField(choices=Dispatch.FAIL_REASONS, required=False, allow_blank=True)
    fail_note = serializers.CharField(max_length=300, required=False, allow_blank=True)


class StopResultSerializer(serializers.Serializer):
    stop = serializers.IntegerField(min_value=1)
    delivered = serializers.BooleanField()
    received_by = serializers.CharField(max_length=80, required=False, allow_blank=True)
    cans_returned = serializers.IntegerField(min_value=0, max_value=1000, required=False, allow_null=True)
    previous_cans = serializers.IntegerField(min_value=0, max_value=1000, required=False, allow_null=True)
    payment = PaymentInSerializer(required=False, allow_null=True)
    fail_reason = serializers.ChoiceField(choices=Dispatch.FAIL_REASONS, required=False, allow_blank=True)
    fail_note = serializers.CharField(max_length=300, required=False, allow_blank=True)


class TripResultsSerializer(serializers.Serializer):
    stops = StopResultSerializer(many=True, allow_empty=False, max_length=services.MAX_STOPS)


def _order(request, pk):
    return get_object_or_404(SalesOrder.objects.select_related('customer', 'delivery_address'),
                             company=request.tenant, pk=pk)


def _detail(request, order):
    order = order_queryset(request.tenant).get(pk=order.pk)
    return Response(OrderDetailSerializer(order, context={'request': request}).data)


class DispatchOrderView(APIView):
    permission_classes = [Allowed('logistics.add_dispatch')]

    def post(self, request, pk):
        order = _order(request, pk)
        writer = DispatchWriteSerializer(data=request.data, context={'request': request})
        writer.is_valid(raise_exception=True)
        data = writer.validated_data
        drop = {}
        other = data.get('delivery_address')
        if other is not None:
            if other.customer_id != order.customer_id:
                raise ValidationError({'delivery_address': 'That drop location belongs to another customer.'})
            drop = other.drop_details()
        drop.update(data.get('drop') or {})
        services.dispatch_order(request.user, order, data['driver'], data.get('vehicle'), data.get('vehicle_number', ''),
                                data.get('dispatched_at'), drop, data.get('instructions', ''), data.get('cash_to_collect'),
                                temperature=data.get('temperature'))
        return _detail(request, order)


def _trip_row(trip):
    """A trip in a list (with `stops_count`, `open_count`, `to_collect` annotated)."""
    return {
        'id': trip.id, 'number': trip.number, 'trip_date': trip.trip_date, 'dispatched_at': trip.dispatched_at,
        'driver': {'id': trip.driver_id, 'name': trip.driver.name, 'mobile': trip.driver.mobile},
        'vehicle_number': trip.vehicle_number, 'status': trip.status, 'status_label': trip.get_status_display(),
        'back_at': trip.back_at, 'stops': trip.stops_count, 'open': trip.open_count, 'to_collect': trip.to_collect or 0,
    }


def _trips(company):
    return (Trip.objects.filter(company=company).select_related('driver')
            .annotate(stops_count=Count('stops'), open_count=Count('stops', filter=Q(stops__outcome=Dispatch.PENDING)),
                      to_collect=Sum('stops__cash_to_collect')))


def _get_trip(request, pk):
    return get_object_or_404(_trips(request.tenant), pk=pk)


class TripsView(APIView):
    """POST: many orders go out on one trip (one driver, one vehicle, one delivery sheet)."""
    permission_classes = [Allowed('logistics.add_dispatch')]
    module = plans.DISPATCH                     # the Dispatch desk & trips module of the plan

    def post(self, request):
        writer = TripWriteSerializer(data=request.data, context={'request': request})
        writer.is_valid(raise_exception=True)
        data = writer.validated_data
        ids = data['orders']
        if len(set(ids)) != len(ids):
            raise ValidationError({'orders': 'An order is chosen twice.'})
        orders = list(SalesOrder.objects.filter(company=request.tenant, pk__in=ids)
                      .select_related('customer', 'delivery_address'))
        if len(orders) != len(ids):
            raise ValidationError({'orders': 'One of the orders was not found. Refresh the page and choose again.'})
        trip = services.dispatch_orders(request.user, orders, data['driver'], data.get('vehicle'),
                                        data.get('vehicle_number', ''), data.get('dispatched_at'),
                                        data.get('instructions', ''), data.get('temperature'), collect=data['collect'])
        return Response(trip_detail(request, _get_trip(request, trip.pk)), status=201)


def customer_bills(customer, keep=()):
    """For the trip page: the customer's bills in the order money collected pays them (ledger.paying_order) with what
    is still due on each — the ones still owing, and the orders in `keep` (theirs on the trip) whatever their balance —
    so the result form follows money collected on one line onto the customer's other bills exactly as the server
    will (a customer with two orders on one trip)."""
    from apps.ledger.models import Payment
    from apps.ledger.services import paying_order
    bills = list(paying_order(customer).only('id', 'total', 'deposit'))
    paid = dict(Payment.objects.filter(order_id__in=[b.id for b in bills], voided=False).order_by().values('order')
                .annotate(s=Sum('amount')).values_list('order', 's'))
    rows = []
    for bill in bills:
        balance = bill.total + bill.deposit - (paid.get(bill.id) or ZERO)       # = ledger.order_balance(bill)
        if balance > 0 or bill.id in keep:
            rows.append({'order': bill.id, 'balance': balance})
    return rows


def trip_detail(request, trip):
    """The trip page: every stop with what the sheet said and, for stops still out, the figures the result form
    works with (the customer's cans and deposit, the order's and the customer's balance now, and the customer's
    bills in paying order). The form works the lines out one after another, as record_trip_results saves them."""
    from apps.ledger.services import customer_balance, customer_cans, order_balance
    from apps.ledger.models import Payment
    stops = list(trip.stops.select_related('order__customer').order_by('stop_no', 'id'))
    collected = dict(Payment.objects.filter(dispatch__trip=trip, voided=False).values('dispatch')
                     .annotate(s=Sum('amount')).values_list('dispatch', 's'))
    now = {}                    # customer id → their figures now (the same for each of their lines)
    on_trip = {}                # customer id → (customer, their orders still out on this trip)
    rows = []
    for stop in stops:
        order, customer = stop.order, stop.order.customer
        row = {
            'id': stop.id, 'stop_no': stop.stop_no, 'attempt': stop.trip_no, 'outcome': stop.outcome,
            'outcome_label': stop.get_outcome_display(),
            'order': {'id': order.id, 'number': order.number, 'status': order.status, 'challan_number': order.challan_number},
            'customer': {'id': customer.id, 'name': customer.name}, 'area': stop.area,
            'receiver_name': stop.drop.get('receiver_name', ''), 'receiver_mobile': stop.drop.get('receiver_mobile', ''),
            'items': services.trip_items_short(stop), 'cans_out': order.cans_out, 'cans_back': order.cans_returned,
            'previous_cans': order.previous_cans,
            'bill_amount': stop.bill_amount, 'paid_before': stop.paid_before, 'previous_balance': stop.previous_balance,
            'cash_to_collect': stop.cash_to_collect, 'collected': collected.get(stop.id, 0),
            'received_by': stop.received_by, 'delivered_at': stop.delivered_at,
            'fail_reason_label': stop.get_fail_reason_display(), 'fail_note': stop.fail_note,
        }
        if stop.outcome == Dispatch.PENDING:
            if customer.id not in now:
                held = customer_cans(customer)
                now[customer.id] = {'customer_due': customer_balance(customer)['due'], 'held_cans': held['cans'],
                                    'held_deposit': held['deposit']}
            on_trip.setdefault(customer.id, (customer, set()))[1].add(order.id)
            row['now'] = {'order_balance': order_balance(order), 'deposit': order.deposit, **now[customer.id]}
        rows.append(row)
    user = request.user
    return {**_trip_row(trip), 'instructions': trip.instructions, 'temperature': trip.temperature,
            'deposit_per_can': trip.company.can_deposit, 'stop_list': rows,
            'customer_bills': {str(pk): customer_bills(customer, keep) for pk, (customer, keep) in on_trip.items()},
            'can': {'record': can(user, 'logistics.change_dispatch'), 'pay': can(user, 'ledger.add_payment')}}


class TripDetailView(APIView):
    permission_classes = [Allowed('logistics.view_dispatch')]
    module = plans.DISPATCH                     # the Dispatch desk & trips module of the plan

    def get(self, request, pk):
        return Response(trip_detail(request, _get_trip(request, pk)))


class TripResultsView(APIView):
    """The driver is back: the results of many stops of one trip, saved together."""
    permission_classes = [Allowed('logistics.change_dispatch')]
    module = plans.DISPATCH                     # the Dispatch desk & trips module of the plan

    def post(self, request, pk):
        trip = _get_trip(request, pk)
        writer = TripResultsSerializer(data=request.data)
        writer.is_valid(raise_exception=True)
        results = []
        for row in writer.validated_data['stops']:
            row = dict(row)
            payment = row.pop('payment', None)
            if payment and payment.get('amount'):
                row['payment'] = payment
            results.append(row)
        services.record_trip_results(request.user, trip, results)
        return Response(trip_detail(request, _get_trip(request, pk)))


class TripSheetView(APIView):
    """The driver's delivery sheet of one trip (print data)."""
    permission_classes = [Allowed('logistics.view_dispatch')]
    module = plans.DISPATCH                     # the Dispatch desk & trips module of the plan

    def get(self, request, pk):
        trip = get_object_or_404(Trip.objects.select_related('driver'), company=request.tenant, pk=pk)
        return Response(delivery_sheet(trip, request.tenant))


class DeliveryView(APIView):
    permission_classes = [Allowed('logistics.change_dispatch')]

    def post(self, request, pk):
        order = _order(request, pk)
        writer = DeliveryWriteSerializer(data=request.data)
        writer.is_valid(raise_exception=True)
        data = dict(writer.validated_data)
        payment = data.pop('payment', None)
        if payment and payment.get('amount'):
            data['payment'] = payment
        services.record_delivery(request.user, order, **data)
        return _detail(request, order)


def challan_data(request, pk):
    """Print data for the delivery challan of the order's latest trip (a re-dispatch prints as Trip 2, 3 …): the same for
    the screen print and the PDF."""
    order = _order(request, pk)
    trip = order.dispatches.select_related('driver', 'trip').order_by('-trip_no').first()
    if trip is None or not order.challan_number:
        raise ValidationError({'detail': 'This order has not been dispatched yet, so it has no challan.'})
    invoice = order.invoices.filter(status='active').first() or order.invoices.order_by('-id').first()
    company = request.tenant
    from apps.ledger.services import customer_cans
    held = customer_cans(order.customer)
    return {
        'cans': {'out': order.cans_out, 'returned': order.cans_returned, 'with_customer': held['cans'],
                 'deposit': order.deposit},
        'challan_number': order.challan_number,
        'trip_no': trip.trip_no,                         # the attempt (2, 3 … after "not delivered")
        'trip_number': trip.trip.number if trip.trip_id else '',     # the vehicle's trip (DS/…) and this order's line
        'stop_no': trip.stop_no,                         # on its delivery sheet, to match the two
        'date': trip.dispatched_at,
        'order_number': order.number,
        'po_number': order.po_number,
        'invoice_number': invoice.number if invoice else '',
        'temperature': trip.temperature,
        'order_remarks': order.remarks,
        'drop': trip.drop,
        'items': trip.items,
        'driver': {'name': trip.driver.name, 'mobile': trip.driver.mobile},
        'vehicle_number': trip.vehicle_number,
        'instructions': trip.instructions,
        'cash_to_collect': trip.cash_to_collect,
        'cancelled': order.status == O.CANCELLED,
        'seller': {'name': company.name, 'address': company.address, 'mobile': company.mobile,
                   'gstin': company.gstin if company.gst_enabled else ''},
        'print': {'copies': CHALLAN_COPIES, 'paper_size': company.paper_size, 'logo': company.logo,
                  'logo_has_name': company.logo_has_name, 'color': company.doc_color},
    }


class ChallanView(APIView):
    permission_classes = [Allowed('logistics.view_dispatch')]

    def get(self, request, pk):
        return Response(challan_data(request, pk))


class ChallanPdfView(APIView):
    """The delivery challan as a PDF file to download (the client's SOP: printable and downloadable)."""
    permission_classes = [Allowed('logistics.view_dispatch')]

    def get(self, request, pk):
        data = challan_data(request, pk)
        response = HttpResponse(challan_pdf(data), content_type='application/pdf')
        safe = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in data['challan_number'])
        response['Content-Disposition'] = f'attachment; filename="challan-{safe}.pdf"'
        response['Cache-Control'] = 'no-store'
        return response


def _board_row(order, trip=None):
    address = order.delivery_address
    invoice = order.active_invoice
    return {
        'id': order.id, 'number': order.number, 'status': order.status, 'status_label': order.get_status_display(),
        'customer': order.customer_id, 'customer_name': order.customer.name, 'customer_mobile': order.customer.mobile,
        'contact_person': order.customer.contact_person, 'address_id': order.delivery_address_id,
        'area': address.area if address else '', 'address': address.address if address else '',
        'landmark': address.landmark if address else '', 'required_date': order.required_date,
        'delivery_type': order.delivery_type, 'remarks': order.remarks, 'total': order.total,
        'invoice_number': invoice.number if invoice else '',
        'items': services.items_short(order.lines.all()),
        'cans_out': order.cans_out, 'cans_returned': order.cans_returned, 'deposit': order.deposit,
        'approval': order.approval,
        'due': order.total + order.deposit - (getattr(order, 'paid', 0) or 0),
        'trip': None if trip is None else {
            'id': trip.trip_id, 'number': trip.trip.number,
            'trip_no': trip.trip_no, 'driver': trip.driver_id, 'driver_name': trip.driver.name,
            'vehicle_number': trip.vehicle_number, 'dispatched_at': trip.dispatched_at,
            'cash_to_collect': trip.cash_to_collect, 'drop': {'receiver_name': trip.drop.get('receiver_name', '')}},
    }


class DispatchBoardView(APIView):
    """Everything the packing / dispatch desk needs: orders waiting to go (due on or before the day, or all of them
    with ?all=1) sorted by area, pickups, orders out, and the trips that are out or went out that day."""
    permission_classes = [Allowed('logistics.view_dispatch')]
    module = plans.DISPATCH                     # the Dispatch desk & trips module of the plan

    def get(self, request):
        day = date_param(request, 'date') or timezone.localdate()
        company = request.tenant
        base = order_queryset(company)
        waiting = base.filter(status__in=[O.CONFIRMED, O.INVOICED, O.NOT_DELIVERED])
        if request.query_params.get('all') != '1':
            waiting = waiting.filter(required_date__lte=day)
        to_dispatch = waiting.filter(delivery_type=O.DELIVERY).order_by(Lower('delivery_address__area'),
                                                                        Lower('customer__name'), 'required_date', 'id')
        to_collect = waiting.filter(delivery_type=O.PICKUP).order_by('required_date', 'id')
        out = base.filter(status=O.OUT).order_by('id')
        open_stops = {t.order_id: t for t in Dispatch.objects.filter(company=company, outcome=Dispatch.PENDING)
                      .select_related('driver', 'trip')}
        trips = _trips(company).filter(Q(status=Trip.OUT) | Q(trip_date=day)).order_by('-dispatched_at', '-id')
        return Response({
            'date': day,
            'to_dispatch': [_board_row(o) for o in to_dispatch],
            'to_collect': [_board_row(o) for o in to_collect],
            'out_for_delivery': [_board_row(o, open_stops.get(o.id)) for o in out],
            'trips': [_trip_row(t) for t in trips],
        })
