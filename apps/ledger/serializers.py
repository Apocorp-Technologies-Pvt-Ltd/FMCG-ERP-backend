# apps/ledger/serializers.py
from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers

from apps.masters.models import Customer
from apps.sales.models import SalesOrder
from core.api import CompanyPK
from core.images import check_image

from .models import CanEntry, Expense, ExpenseCategory, HandOver, Payment

BILL_MAX_BYTES = 400 * 1024          # the app shrinks a phone photo to well under this before sending it


class PaymentSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='customer.name', read_only=True)
    order_number = serializers.CharField(source='order.number', read_only=True, default='')
    mode_label = serializers.CharField(source='get_mode_display', read_only=True)
    receiver = serializers.CharField(source='receiver_key', read_only=True)
    receiver_name = serializers.CharField(read_only=True)
    created_by_name = serializers.CharField(source='created_by.display_name', read_only=True)

    class Meta:
        model = Payment
        fields = ['id', 'customer', 'customer_name', 'order', 'order_number', 'received_at', 'amount', 'mode', 'mode_label',
                  'receiver', 'receiver_name', 'reference', 'note', 'to_owner', 'settled', 'handed_over', 'handed_over_at',
                  'voided', 'void_reason', 'created_by_name']


class PaymentInSerializer(serializers.Serializer):
    customer = CompanyPK(Customer, required=False)
    order = CompanyPK(SalesOrder, required=False, allow_null=True)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'),
                                      error_messages={'min_value': 'Enter the amount received.'})
    mode = serializers.ChoiceField(choices=Payment.MODES)
    received_by = serializers.CharField(max_length=20)
    reference = serializers.CharField(max_length=60, required=False, allow_blank=True)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)
    received_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs):
        order = attrs.get('order')
        if not attrs.get('customer') and not order:
            raise serializers.ValidationError({'customer': 'Choose the customer.'})
        if order is not None:
            attrs['customer'] = attrs.get('customer') or order.customer
        return attrs


class CanEntrySerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source='order.number', read_only=True, default='')
    created_by_name = serializers.CharField(source='created_by.display_name', read_only=True)

    class Meta:
        model = CanEntry
        fields = ['id', 'at', 'order', 'order_number', 'cans_out', 'cans_in', 'deposit', 'note', 'created_by_name']


class CanAdjustSerializer(serializers.Serializer):
    customer = CompanyPK(Customer)
    cans_in = serializers.IntegerField(min_value=0, max_value=1000, required=False, default=0)
    cans_out = serializers.IntegerField(min_value=0, max_value=1000, required=False, default=0)
    deposit = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, default=Decimal('0'),
                                       min_value=Decimal('-1000000'), max_value=Decimal('1000000'))
    note = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')


class HandOverSerializer(serializers.ModelSerializer):
    holder = serializers.CharField(source='holder_key', read_only=True)
    holder_name = serializers.CharField(read_only=True)
    received_by_name = serializers.CharField(source='received_by.display_name', read_only=True)
    kind_label = serializers.CharField(source='get_kind_display', read_only=True)

    class Meta:
        model = HandOver
        fields = ['id', 'kind', 'kind_label', 'at', 'amount', 'holder', 'holder_name', 'received_by_name', 'note', 'voided',
                  'void_reason']


class ExpenseCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ExpenseCategory
        fields = ['id', 'name', 'is_active']


class ExpenseSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source='category.name', read_only=True)
    paid_from_label = serializers.CharField(source='get_paid_from_display', read_only=True)
    holder = serializers.CharField(source='holder_key', read_only=True)
    holder_name = serializers.CharField(read_only=True)
    has_bill = serializers.SerializerMethodField()
    created_by_name = serializers.CharField(source='created_by.display_name', read_only=True)

    class Meta:
        model = Expense
        fields = ['id', 'number', 'spent_on', 'amount', 'category', 'category_name', 'paid_to', 'paid_from',
                  'paid_from_label', 'holder', 'holder_name', 'reference', 'note', 'has_bill', 'voided', 'void_reason',
                  'voided_at', 'created_by_name', 'created_at']

    def get_has_bill(self, obj):
        return bool(obj.bill)


class ExpenseInSerializer(serializers.Serializer):
    spent_on = serializers.DateField(required=False)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'),
                                      error_messages={'min_value': 'Enter the amount spent.'})
    category = CompanyPK(ExpenseCategory, error_messages={'does_not_exist': 'Choose what the money was spent on.'})
    paid_to = serializers.CharField(max_length=100)
    paid_from = serializers.ChoiceField(choices=Expense.PAID_FROM)
    holder = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    reference = serializers.CharField(max_length=60, required=False, allow_blank=True, default='')
    note = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
    bill = serializers.CharField(max_length=600_000, required=False, allow_blank=True, default='', trim_whitespace=False)

    def validate_spent_on(self, value):
        return value or timezone.localdate()

    def validate_bill(self, value):
        return check_image(value, 'bill photo', BILL_MAX_BYTES)


class HandOverInSerializer(serializers.Serializer):
    receiver = serializers.CharField(max_length=20)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'), required=False,
                                      allow_null=True, error_messages={'min_value': 'Enter the amount.'})
    note = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
