# apps/ledger/views.py — payments (who received the money, money with staff, hand-overs to the owner), expenses and
# returnable cans.
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.masters.models import Customer
from apps.sales.models import SalesOrder
from apps.sales.views import date_param
from core import plans
from core.api import CompanyViewSet, clean_text
from core.permissions import Allowed, IsCompanyUser, IsOwner, NotAllowed, can

from . import services
from .models import CanEntry, Expense, ExpenseCategory, HandOver, Payment
from .serializers import (CanAdjustSerializer, CanEntrySerializer, ExpenseCategorySerializer, ExpenseInSerializer,
                          ExpenseSerializer, HandOverInSerializer, HandOverSerializer, PaymentInSerializer,
                          PaymentSerializer)

MAX_DAYS = 400


def period(request, default_from=None):
    """?date_from / ?date_to (default: this month so far), at most about a year."""
    today = timezone.localdate()
    date_from = date_param(request, 'date_from') or default_from or today.replace(day=1)
    date_to = date_param(request, 'date_to') or today
    if date_from > date_to:
        raise ValidationError({'detail': 'The "from" date is after the "to" date.'})
    if (date_to - date_from).days > MAX_DAYS:
        raise ValidationError({'detail': 'Choose a period of about a year or less.'})
    return date_from, date_to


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
        """{receiver, amount (leave out = all they hold), note}"""
        data = HandOverInSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        entry, still_held, cleared = services.hand_over(request.user, v['receiver'], v.get('amount'), v.get('note', ''))
        return Response({'id': entry.pk, 'amount': entry.amount, 'still_held': still_held, 'count': cleared})

    @action(detail=False, methods=['post'], url_path='pay-back', permission_classes=[Allowed('ledger.hand_over_payment')])
    def pay_back(self, request):
        """{receiver, amount (leave out = all the business owes them), note}"""
        data = HandOverInSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        entry, still_owed = services.pay_back(request.user, v['receiver'], v.get('amount'), v.get('note', ''))
        return Response({'id': entry.pk, 'amount': entry.amount, 'still_owed': still_owed})

    @action(detail=False, methods=['get'], permission_classes=[Allowed('ledger.hand_over_payment')])
    def statement(self, request):
        """?holder=user:ID|driver:ID&date_from&date_to — the person's collected money, like a passbook."""
        date_from, date_to = period(request)
        return Response(services.statement(request.tenant, request.query_params.get('holder'), date_from, date_to))


class HandOverViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """GET: hand-overs and pay-backs (filters: holder, date_from, date_to). POST <id>/void/: cancel one entered by
    mistake."""
    serializer_class = HandOverSerializer
    permission_classes = [Allowed('ledger.hand_over_payment')]
    http_method_names = ['get', 'post', 'head', 'options']

    def get_queryset(self):
        qs = (HandOver.objects.filter(company=self.request.tenant)
              .select_related('holder_user', 'holder_driver', 'received_by'))
        kind, _, raw = self.request.query_params.get('holder', '').partition(':')
        if raw.isdigit() and kind in ('user', 'driver'):
            qs = qs.filter(**{f'holder_{kind}_id': int(raw)})
        date_from, date_to = date_param(self.request, 'date_from'), date_param(self.request, 'date_to')
        if date_from:
            qs = qs.filter(at__date__gte=date_from)
        if date_to:
            qs = qs.filter(at__date__lte=date_to)
        return qs

    @action(detail=True, methods=['post'])
    def void(self, request, pk=None):
        entry = services.void_hand_over(request.user, self.get_object(), request.data.get('reason'))
        return Response(HandOverSerializer(entry).data)


class CanOpenExpenses(IsCompanyUser):
    """The expense book: those who record expenses (they see their own) and those who see all of them."""
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        if can(request.user, 'ledger.add_expense') or can(request.user, 'ledger.view_expense'):
            return True
        raise NotAllowed('The owner has not allowed you to see expenses. Ask the owner if you need it.')


class ExpenseViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet):
    """GET: expenses, newest first (filters: date_from, date_to, category, paid_from, holder, search, cancelled=0).
    POST: record one. Without "see all expenses" a login sees only the ones it entered."""
    serializer_class = ExpenseSerializer
    permission_classes = [CanOpenExpenses]
    module = plans.EXPENSES
    http_method_names = ['get', 'post', 'head', 'options']

    def get_queryset(self):
        user = self.request.user
        qs = (Expense.objects.filter(company=self.request.tenant).defer('bill')
              .select_related('category', 'holder_user', 'holder_driver', 'created_by'))
        if not services.may_see_all_expenses(user):
            qs = qs.filter(created_by=user)
        if self.action not in ('list', 'summary'):
            return qs
        p = self.request.query_params
        date_from, date_to = date_param(self.request, 'date_from'), date_param(self.request, 'date_to')
        if date_from:
            qs = qs.filter(spent_on__gte=date_from)
        if date_to:
            qs = qs.filter(spent_on__lte=date_to)
        if p.get('category', '').isdigit():
            qs = qs.filter(category_id=int(p['category']))
        if p.get('paid_from') in dict(Expense.PAID_FROM):
            qs = qs.filter(paid_from=p['paid_from'])
        kind, _, raw = p.get('holder', '').partition(':')
        if raw.isdigit() and kind in ('user', 'driver'):
            qs = qs.filter(**{f'holder_{kind}_id': int(raw)})
        if p.get('cancelled') == '0':
            qs = qs.filter(voided=False)
        words = clean_text(p.get('search', ''))[:60]
        if words:
            qs = qs.filter(Q(paid_to__icontains=words) | Q(number__icontains=words) | Q(note__icontains=words)
                           | Q(reference__icontains=words))
        return qs

    def create(self, request):
        data = ExpenseInSerializer(data=request.data, context={'request': request})
        data.is_valid(raise_exception=True)
        v = data.validated_data
        expense = services.record_expense(request.user, v.get('spent_on') or timezone.localdate(), v['amount'],
                                          v['category'], v['paid_to'], v['paid_from'], holder=v['holder'],
                                          reference=v['reference'], note=v['note'], bill=v['bill'])
        return Response(ExpenseSerializer(expense).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def void(self, request, pk=None):
        expense = services.void_expense(request.user, self.get_object(), request.data.get('reason'))
        return Response(ExpenseSerializer(expense).data)

    @action(detail=True, methods=['get'])
    def bill(self, request, pk=None):
        """The bill photo (kept out of the list: it is big)."""
        expense = self.get_object()
        return Response({'bill': Expense.objects.filter(pk=expense.pk).values_list('bill', flat=True).first() or ''})

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Totals for the same filters as the list (cancelled ones never count)."""
        return Response(services.expense_summary(self.get_queryset()))

    @action(detail=False, methods=['get'])
    def holders(self, request):
        """Whose collection this login may pay from, with what each holds now."""
        return Response(services.expense_holders(request.user))


class ExpenseCategoryViewSet(CompanyViewSet):
    """What money is spent on. Everyone who opens the expense book sees them; only the owner adds, renames or switches
    them off (never deleted: old expenses keep their category)."""
    queryset = ExpenseCategory.objects.all()
    serializer_class = ExpenseCategorySerializer
    module = plans.EXPENSES
    pagination_class = None

    def get_permissions(self):
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            return [CanOpenExpenses()]
        return [IsOwner()]

    def list(self, request, *args, **kwargs):
        services.ensure_categories(request.tenant)
        return super().list(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        category = services.add_category(request.user, request.data.get('name'))
        return Response(ExpenseCategorySerializer(category).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        active = request.data.get('is_active')
        if active is not None and not isinstance(active, bool):
            raise ValidationError({'is_active': 'Must be true or false.'})
        category = services.change_category(request.user, self.get_object(), name=request.data.get('name'),
                                            is_active=active)
        return Response(ExpenseCategorySerializer(category).data)

    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)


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
