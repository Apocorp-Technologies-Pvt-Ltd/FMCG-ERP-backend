# apps/sales/views.py — orders and invoices.
from decimal import Decimal, InvalidOperation

from django.db.models import DecimalField, OuterRef, Prefetch, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.logistics.models import Dispatch
from core.permissions import Allowed, need

from . import services
from .models import Invoice, OrderLine, SalesOrder
from .serializers import (InvoiceListSerializer, InvoiceSerializer, OrderDetailSerializer, OrderListSerializer,
                          OrderWriteSerializer)

TAX_COPIES = ['Original for Recipient', 'Duplicate for Transporter', 'Triplicate for Supplier']
PLAIN_COPIES = ['Customer Copy', 'Office Copy', 'Extra Copy']


def date_param(request, name):
    raw = request.query_params.get(name)
    if not raw:
        return None
    value = parse_date(raw)
    if value is None:
        raise ValidationError({'detail': f'"{raw}" is not a date (use YYYY-MM-DD).'})
    return value


def money_param(data, name):
    raw = data.get(name)
    if raw in (None, ''):
        return None
    try:
        value = Decimal(str(raw))
    except InvalidOperation as exc:
        raise ValidationError({name: 'Enter an amount.'}) from exc
    if value < 0 or value > Decimal('100000000'):
        raise ValidationError({name: 'Enter an amount of 0 or more.'})
    return value.quantize(Decimal('0.01'))


def cans_param(data, name):
    raw = data.get(name)
    if raw in (None, ''):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError({name: 'Enter a number of cans.'}) from exc
    if value < 0 or value > 1000:
        raise ValidationError({name: 'Enter a number of cans between 0 and 1000.'})
    return value


def payment_param(data):
    """An optional {amount, mode, received_by, reference} taken together with a delivery or pickup."""
    payment = data.get('payment')
    if not payment:
        return None
    if not isinstance(payment, dict):
        raise ValidationError({'payment': 'Payment details are not readable.'})
    amount = money_param(payment, 'amount')
    if not amount:
        return None
    return {'amount': amount, 'mode': str(payment.get('mode', 'cash')), 'received_by': str(payment.get('received_by', '')),
            'reference': str(payment.get('reference', ''))[:60]}


def moment_param(data, name):
    raw = data.get(name)
    if not raw:
        return None
    value = parse_datetime(str(raw))
    if value is None:
        raise ValidationError({name: 'Enter a date and time.'})
    return value


def order_queryset(company):
    from apps.ledger.models import Payment
    paid = (Payment.objects.filter(order=OuterRef('pk'), voided=False).order_by().values('order')
            .annotate(s=Sum('amount')).values('s')[:1])
    money = DecimalField(max_digits=14, decimal_places=2)
    return (SalesOrder.objects.filter(company=company)
            .annotate(paid=Coalesce(Subquery(paid, output_field=money), Value(0), output_field=money))
            .select_related('customer', 'delivery_address', 'created_by', 'cancelled_by', 'company')
            .prefetch_related(Prefetch('lines', queryset=OrderLine.objects.select_related('product')),
                              Prefetch('invoices', queryset=Invoice.objects.order_by('-id')),
                              Prefetch('dispatches', queryset=Dispatch.objects.select_related('driver', 'trip').order_by('-trip_no'))))


class OrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    http_method_names = ['get', 'post', 'patch', 'head', 'options']
    permission_classes = [Allowed('sales.view_salesorder')]     # every action also checks its own permission

    def get_serializer_class(self):
        return OrderListSerializer if self.action == 'list' else OrderDetailSerializer

    def get_queryset(self):
        qs = order_queryset(self.request.tenant)
        if self.action != 'list':
            return qs
        p = self.request.query_params
        date_from, date_to = date_param(self.request, 'date_from'), date_param(self.request, 'date_to')
        if date_from:
            qs = qs.filter(order_date__gte=date_from)
        if date_to:
            qs = qs.filter(order_date__lte=date_to)
        due = date_param(self.request, 'due')
        if due:
            qs = qs.filter(required_date__lte=due)
        if p.get('customer', '').isdigit():
            qs = qs.filter(customer_id=int(p['customer']))
        if p.get('status') == 'awaiting_approval':             # over the credit limit, waiting for management
            qs = qs.filter(approval=SalesOrder.AWAITING).exclude(status=SalesOrder.CANCELLED)
        elif p.get('status'):
            qs = qs.filter(status__in=[s for s in p['status'].split(',') if s])
        if p.get('delivery_type'):
            qs = qs.filter(delivery_type=p['delivery_type'])
        search = p.get('search', '').strip()
        if search:
            qs = qs.filter(Q(number__icontains=search) | Q(customer__name__icontains=search) | Q(po_number__icontains=search)
                           | Q(customer__mobile__contains=search) | Q(invoices__number__icontains=search)).distinct()
        return qs

    def _detail(self, order, code=status.HTTP_200_OK):
        order = order_queryset(self.request.tenant).get(pk=order.pk)
        return Response(OrderDetailSerializer(order, context={'request': self.request}).data, status=code)

    def create(self, request):
        need(request.user, 'sales.add_salesorder')
        writer = OrderWriteSerializer(data=request.data, context={'request': request, 'creating': True})
        writer.is_valid(raise_exception=True)
        if writer.validated_data.get('issue_invoice'):
            need(request.user, 'sales.add_invoice')
        order = services.save_order(request.user, dict(writer.validated_data))
        return self._detail(order, status.HTTP_201_CREATED)

    def partial_update(self, request, pk=None):
        need(request.user, 'sales.change_salesorder')
        order = self.get_object()
        writer = OrderWriteSerializer(data=request.data, partial=True, context={'request': request})
        writer.is_valid(raise_exception=True)
        if writer.validated_data.get('issue_invoice'):
            need(request.user, 'sales.add_invoice')
        order = services.save_order(request.user, dict(writer.validated_data), order)
        return self._detail(order)

    @action(detail=True, methods=['post'])
    def invoice(self, request, pk=None):
        need(request.user, 'sales.add_invoice')
        services.issue_invoice(request.user, self.get_object())
        return self._detail(self.get_object())

    @action(detail=True, methods=['post'], url_path='approve-credit')
    def approve_credit(self, request, pk=None):
        order = services.approve_credit(request.user, self.get_object())
        return self._detail(order)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        order = services.cancel_order(request.user, self.get_object(), request.data.get('reason'))
        return self._detail(order)

    @action(detail=True, methods=['post'], url_path='cancel-invoice')
    def cancel_invoice(self, request, pk=None):
        order = self.get_object()
        invoice = services.active_invoice(order)
        if invoice is None:
            raise ValidationError({'detail': 'This order has no live invoice.'})
        services.cancel_invoice(request.user, invoice, request.data.get('reason'))
        return self._detail(order)

    @action(detail=True, methods=['post'])
    def collect(self, request, pk=None):
        need(request.user, 'logistics.change_dispatch')
        order = self.get_object()                       # first: another company's order is simply not found
        received_by = ' '.join(str(request.data.get('received_by', '')).split())
        if not received_by:
            raise ValidationError({'received_by': 'Write who collected the goods.'})
        order = services.collect_pickup(request.user, order, received_by[:80],
                                        cans_param(request.data, 'cans_returned'),
                                        cans_param(request.data, 'previous_cans'),
                                        payment_param(request.data),
                                        moment_param(request.data, 'collected_at'))
        return self._detail(order)


class InvoiceViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    http_method_names = ['get', 'post', 'head', 'options']
    permission_classes = [Allowed('sales.view_salesorder')]
    view_only_ok = ('print_copy',)              # a view-only company can still print (core/plans.py)

    def get_serializer_class(self):
        return InvoiceListSerializer if self.action == 'list' else InvoiceSerializer

    def get_queryset(self):
        qs = (Invoice.objects.filter(company=self.request.tenant)
              .select_related('order', 'cancelled_by').prefetch_related('lines'))
        if self.action == 'list':
            date_from, date_to = date_param(self.request, 'date_from'), date_param(self.request, 'date_to')
            if date_from:
                qs = qs.filter(invoice_date__gte=date_from)
            if date_to:
                qs = qs.filter(invoice_date__lte=date_to)
            if self.request.query_params.get('status'):
                qs = qs.filter(status=self.request.query_params['status'])
            search = self.request.query_params.get('search', '').strip()
            if search:
                qs = qs.filter(Q(number__icontains=search) | Q(buyer__name__icontains=search))
        return qs

    @action(detail=True, methods=['post'], url_path='print')
    def print_copy(self, request, pk=None):
        """Everything the printer needs. Counts the print: every print after the first is marked REPRINT."""
        need(request.user, 'sales.print_invoice')
        invoice, reprint = services.mark_printed(self.get_object())
        invoice = self.get_queryset().get(pk=invoice.pk)
        company = request.tenant
        copies = TAX_COPIES if invoice.kind == Invoice.TAX else PLAIN_COPIES[:company.invoice_copies]
        return Response({
            'invoice': InvoiceSerializer(invoice, context={'request': request}).data,
            'print': {'reprint': reprint, 'copies': copies, 'paper_size': company.paper_size, 'logo': company.logo,
                      'logo_has_name': company.logo_has_name, 'color': company.doc_color},
            # returnable cans and can deposit: not part of the bill, printed under it
            'cans': {'out': invoice.order.cans_out, 'returned': invoice.order.cans_returned, 'deposit': invoice.order.deposit},
        })
