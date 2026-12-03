# apps/ledger/serializers.py
from decimal import Decimal

from rest_framework import serializers

from apps.masters.models import Customer
from apps.sales.models import SalesOrder
from core.api import CompanyPK

from .models import CanEntry, Payment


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
                  'receiver', 'receiver_name', 'reference', 'note', 'handed_over', 'handed_over_at', 'voided', 'void_reason',
                  'created_by_name']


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
