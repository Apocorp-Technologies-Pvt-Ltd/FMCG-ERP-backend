# apps/masters/views.py
from django.db import transaction
from django.db.models import DecimalField, F, IntegerField, OuterRef, Prefetch, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Greatest, Least
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from core.api import CompanyViewSet, flag
from core.models import audit
from core.permissions import Allowed, IsCompanyUser, need

from .models import Customer, CustomerRate, DeliveryAddress, Driver, Product, Vehicle
from .serializers import (CustomerListSerializer, CustomerRateItemSerializer, CustomerSerializer, DriverSerializer,
                          ProductSerializer, VehicleSerializer)


def _sum_per_customer(queryset, expression, field):
    total = queryset.order_by().values('customer').annotate(s=Sum(expression)).values('s')[:1]
    return Coalesce(Subquery(total, output_field=field), Value(0), output_field=field)


def with_balances(queryset):
    """Adds `cans` (cans with the customer) and `due` to each customer, in the same query. `due` is the same figure as
    ledger.services.customer_balance: billed orders (bill + can deposit) − everything paid + the advance kept for
    orders not billed yet (paid on such an order, up to its value)."""
    from apps.ledger.models import CanEntry, Payment
    from apps.sales.models import SalesOrder
    money = DecimalField(max_digits=14, decimal_places=2)
    cans = _sum_per_customer(CanEntry.objects.filter(customer=OuterRef('pk')), F('cans_out') - F('cans_in'), IntegerField())
    billed = _sum_per_customer(SalesOrder.objects.filter(customer=OuterRef('pk')).exclude(status__in=['confirmed', 'cancelled']),
                               F('total') + F('deposit'), money)
    paid = _sum_per_customer(Payment.objects.filter(customer=OuterRef('pk'), voided=False), F('amount'), money)
    paid_on_order = (Payment.objects.filter(order=OuterRef('pk'), customer=OuterRef('customer'), voided=False)
                     .order_by().values('order').annotate(s=Sum('amount')).values('s')[:1])
    not_billed = (SalesOrder.objects.filter(customer=OuterRef('pk'), status='confirmed')
                  .annotate(on_it=Coalesce(Subquery(paid_on_order, output_field=money), Value(0), output_field=money)))
    advance = _sum_per_customer(not_billed, Least(F('on_it'), Greatest(F('total') + F('deposit'), Value(0), output_field=money),
                                                  output_field=money), money)
    return queryset.annotate(cans=cans, due=billed - paid + advance)


def ChangeNeeds(add_perm, change_perm):
    """Everyone signed in can read (the order screen and the dispatch desk need the lists); adding and changing need
    the owner's permission."""
    class _Needs(IsCompanyUser):
        def has_permission(self, request, view):
            if not super().has_permission(request, view):
                return False
            if request.method == 'POST':
                need(request.user, add_perm)
            elif request.method in ('PUT', 'PATCH'):
                need(request.user, change_perm)
            return True
    return _Needs


class CustomerViewSet(CompanyViewSet):
    """Counter staff and the owner register and edit customers; search by name, mobile or code."""
    queryset = Customer.objects.prefetch_related(Prefetch('addresses', queryset=DeliveryAddress.objects.order_by('-is_default', 'id')))

    def get_serializer_class(self):
        return CustomerListSerializer if self.action == 'list' else CustomerSerializer

    def get_permissions(self):
        if self.action == 'create':
            return [Allowed('masters.add_customer')()]
        if self.action in ('update', 'partial_update'):
            return [Allowed('masters.change_customer')()]
        return [Allowed('masters.view_customer')()]          # list, details, rates (the order screen's pre-fill)

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        search = params.get('search', '').strip()
        if search:
            digits = ''.join(ch for ch in search if ch.isdigit())
            condition = Q(name__icontains=search) | Q(code__icontains=search) | Q(contact_person__icontains=search)
            if len(digits) >= 3:
                condition |= Q(mobile__contains=digits) | Q(alt_mobile__contains=digits)
            qs = qs.filter(condition)
        if flag(self.request, 'active'):
            qs = qs.filter(is_active=True)
        if params.get('area'):
            qs = qs.filter(addresses__is_default=True, addresses__area__iexact=params['area'].strip())
        if self.action == 'list':
            qs = with_balances(qs)
        return qs

    def perform_update(self, serializer):
        was_active, old_limit = serializer.instance.is_active, serializer.instance.credit_limit
        customer = serializer.save()
        if was_active != customer.is_active:
            audit(self.request.user, 'customer_on' if customer.is_active else 'customer_off', 'customer', customer.pk, customer.name)
        if old_limit != customer.credit_limit:
            audit(self.request.user, 'credit_limit_changed', 'customer', customer.pk, customer.name,
                  old='' if old_limit is None else str(old_limit),
                  new='' if customer.credit_limit is None else str(customer.credit_limit))
            from apps.sales.services import release_waiting
            release_waiting(self.request.user, customer)

    @action(detail=True, methods=['get', 'post'])
    def rates(self, request, pk=None):
        """GET: every active product with this customer's rate (if any). POST (owner): save the customer's rates."""
        customer = self.get_object()
        if request.method == 'POST':
            need(request.user, 'masters.change_customerrate')
            items = CustomerRateItemSerializer(data=request.data, many=True)
            items.is_valid(raise_exception=True)
            products = {p.id: p for p in Product.objects.filter(company=request.tenant)}
            current = {r.product_id: r for r in customer.rates.all()}
            changes = []
            with transaction.atomic():
                for item in items.validated_data:
                    product = products.get(item['product'])
                    if product is None:
                        raise ValidationError({'detail': 'One of the products was not found.'})
                    old = current.get(product.id)
                    if item['rate'] is None:
                        if old:
                            old.delete()
                            changes.append([product.name, str(old.rate), None])
                    elif old is None:
                        CustomerRate.objects.create(customer=customer, product=product, rate=item['rate'])
                        changes.append([product.name, None, str(item['rate'])])
                    elif old.rate != item['rate']:
                        changes.append([product.name, str(old.rate), str(item['rate'])])
                        old.rate = item['rate']
                        old.save(update_fields=['rate', 'updated_at'])
                if changes:
                    audit(request.user, 'customer_rates_changed', 'customer', customer.pk, customer.name, changes=changes)
        rates = {r.product_id: r.rate for r in customer.rates.all()}
        products = Product.objects.filter(company=request.tenant, is_active=True)
        return Response([{'product': p.id, 'product_name': p.name, 'unit': p.unit, 'default_rate': p.default_rate,
                          'rate': rates.get(p.id)} for p in products])


class ProductViewSet(CompanyViewSet):
    queryset = Product.objects.all()
    serializer_class = ProductSerializer
    permission_classes = [ChangeNeeds('masters.add_product', 'masters.change_product')]
    pagination_class = None          # a soft-serve maker has tens of products, not thousands

    def get_queryset(self):
        qs = super().get_queryset()
        if flag(self.request, 'active'):
            qs = qs.filter(is_active=True)
        return qs

    def perform_update(self, serializer):
        before = serializer.instance.default_rate
        product = serializer.save()
        if before != product.default_rate:
            audit(self.request.user, 'default_rate_changed', 'product', product.pk, product.name,
                  old=str(before), new=str(product.default_rate))


class DriverViewSet(CompanyViewSet):
    queryset = Driver.objects.all()
    serializer_class = DriverSerializer
    permission_classes = [ChangeNeeds('masters.change_driver', 'masters.change_driver')]
    pagination_class = None


class VehicleViewSet(CompanyViewSet):
    queryset = Vehicle.objects.all()
    serializer_class = VehicleSerializer
    permission_classes = [ChangeNeeds('masters.change_vehicle', 'masters.change_vehicle')]
    pagination_class = None
