# apps/ledger/views.py — payments (who received the money, hand-over to the owner) and returnable cans.
from django.shortcuts import get_object_or_404
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.masters.models import Customer
from apps.sales.models import SalesOrder
from apps.sales.views import date_param
from core.permissions import Allowed

from . import services
from .models import CanEntry, Payment
from .serializers import CanAdjustSerializer, CanEntrySerializer, PaymentInSerializer, PaymentSerializer


class PaymentViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet):
    """GET: payments (filters: customer, order, date_from, date_to, receiver, pending=1). POST: record a payment."""
    serializer_class = PaymentSerializer
    http_method_names = ['get', 'post', 'head', 'options']

    def get_permissions(self):
        if self.action == 'list':                     # the Payments page
            return [Allowed('ledger.view_payment')()]
        return super().get_permissions()

    def get_queryset(self):
        qs = (Payment.objects.filter(company=self.request.tenant)
              .select_related('customer', 'order', 'received_by_user', 'received_by_driver', 'created_by'))
        p = self.request.query_params
        if p.get('customer', '').isdigit():
            qs = qs.filter(customer_id=int(p['customer']))
        if p.get('order', '').isdigit():
            qs = qs.filter(order_id=int(p['order']))
        date_from, date_to = date_param(self.request, 'date_from'), date_param(self.request, 'date_to')
        if date_from:
            qs = qs.filter(received_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(received_at__date__lte=date_to)
        kind, _, raw = p.get('receiver', '').partition(':')
        if raw.isdigit() and kind in ('user', 'driver'):
            qs = qs.filter(**{f'received_by_{kind}_id': int(raw)})
        if p.get('pending') == '1':
            qs = qs.filter(handed_over=False, voided=False)
        return qs

    def create(self, request):
        data = PaymentInSerializer(data=request.data, context={'request': request})
        data.is_valid(raise_exception=True)
        v = data.validated_data
        payment = services.record_payment(request.user, v['customer'], v['amount'], v['mode'], v['received_by'],
                                          order=v.get('order'), reference=v.get('reference', ''), note=v.get('note', ''),
                                          at=v.get('received_at'))
        return Response(PaymentSerializer(payment).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def void(self, request, pk=None):
        payment = services.void_payment(request.user, self.get_object(), request.data.get('reason'))
        return Response(PaymentSerializer(payment).data)

    @action(detail=False, methods=['get'])
    def receivers(self, request):
        return Response(services.receivers(request.tenant))

    @action(detail=False, methods=['get'], url_path='with-staff', permission_classes=[Allowed('ledger.hand_over_payment')])
    def with_staff(self, request):
        return Response(services.with_staff(request.tenant))

    @action(detail=False, methods=['post'], url_path='hand-over', permission_classes=[Allowed('ledger.hand_over_payment')])
    def hand_over(self, request):
        total, count = services.hand_over(request.user, request.data.get('receiver'))
        return Response({'amount': total, 'count': count})


class CustomerCansView(APIView):
    """Cans with the customer, deposit held, and their can history. `?exclude_order=<id>` leaves that (open) order's
    own empties and refund out of the "still free" figures — what the order screen needs while changing that order."""
    permission_classes = [Allowed('masters.view_customer')]

    def get(self, request, pk):
        customer = get_object_or_404(Customer, company=request.tenant, pk=pk)
        exclude = None
        raw = request.query_params.get('exclude_order')
        if raw:
            if not raw.isdigit():
                return Response({'detail': 'exclude_order must be an order id.'}, status=status.HTTP_400_BAD_REQUEST)
            exclude = get_object_or_404(SalesOrder, company=request.tenant, customer=customer, pk=int(raw))
        entries = CanEntry.objects.filter(customer=customer).select_related('order', 'created_by')[:60]
        return Response({**services.customer_cans(customer, exclude_order=exclude), **services.customer_balance(customer),
                         'exposure': services.customer_exposure(customer, exclude_order=exclude),
                         'credit_limit': customer.credit_limit,
                         'entries': CanEntrySerializer(entries, many=True).data})


class CanAdjustView(APIView):
    """Cans or deposit outside an order (empties brought back on their own, deposit returned …)."""

    def post(self, request):
        data = CanAdjustSerializer(data=request.data, context={'request': request})
        data.is_valid(raise_exception=True)
        v = data.validated_data
        entry = services.adjust_cans(request.user, v['customer'], v['cans_in'], v['cans_out'], v['deposit'], v['note'])
        return Response(CanEntrySerializer(entry).data, status=status.HTTP_201_CREATED)
