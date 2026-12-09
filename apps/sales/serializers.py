# apps/sales/serializers.py
from decimal import Decimal

from rest_framework import serializers

from apps.logistics.models import Dispatch
from apps.masters.models import Customer, DeliveryAddress, Product
from apps.masters.serializers import DeliveryAddressSerializer
from core.api import CompanyPK, clean_text

from .models import Invoice, InvoiceLine, OrderLine, SalesOrder
from .cans import cans_for, in_cans, packs_text
from .services import order_actions


def order_due(order):
    """Bill + can deposit − paid. Nothing is due on a cancelled order (money paid on it shows as negative)."""
    paid = getattr(order, 'paid', None) or 0
    if order.status == SalesOrder.CANCELLED:
        return -paid
    return order.total + order.deposit - paid


# ── writing an order ─────────────────────────────────────────────────────────────────────────────────────────────────

class LineInSerializer(serializers.Serializer):
    product = CompanyPK(Product)
    discount_pct = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal('0'), max_value=Decimal('100'),
                                            required=False, default=Decimal('0'),
                                            error_messages={'max_value': 'A line discount cannot be more than 100 per cent.',
                                                            'min_value': 'A line discount cannot be less than 0.'})
    quantity = serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal('0.001'), max_value=Decimal('100000'),
                                        error_messages={'min_value': 'Quantity must be more than 0.',
                                                        'max_value': 'That quantity is too large.'})
    rate = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'), max_value=Decimal('10000000'),
                                    error_messages={'min_value': 'Rate must be more than 0.',
                                                    'max_value': 'That rate is too large.'})


class OrderWriteSerializer(serializers.Serializer):
    customer = CompanyPK(Customer, required=False)
    delivery_address = CompanyPK(DeliveryAddress, company_path='customer__company', required=False, allow_null=True)
    order_date = serializers.DateField(required=False)
    required_date = serializers.DateField(required=False)
    delivery_type = serializers.ChoiceField(choices=SalesOrder.DELIVERY_TYPES, required=False)
    remarks = serializers.CharField(max_length=300, allow_blank=True, required=False)
    po_number = serializers.CharField(max_length=30, allow_blank=True, required=False)
    discount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'), required=False)
    freight = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0'), max_value=Decimal('1000000'),
                                       required=False, error_messages={'min_value': 'Freight / transport cannot be less than 0.',
                                                                        'max_value': 'That freight amount is too large.'})
    lines = LineInSerializer(many=True, required=False, allow_empty=False, max_length=100)
    # full cans out: worked out from the items (apps/sales/cans.py) unless the counter types the number (null = worked
    # out); the deposit always follows the cans
    cans_out = serializers.IntegerField(min_value=0, max_value=1000, required=False, allow_null=True)
    cans_returned = serializers.IntegerField(min_value=0, max_value=1000, required=False)
    previous_cans = serializers.IntegerField(min_value=0, max_value=1000, required=False)
    updated_at = serializers.DateTimeField(required=False)
    issue_invoice = serializers.BooleanField(required=False, default=False)
    approve_credit = serializers.BooleanField(required=False, default=False)   # over the credit limit: approve at once

    def validate_remarks(self, value):
        return clean_text(value)

    def validate_po_number(self, value):
        return clean_text(value)

    def validate(self, attrs):
        if self.context.get('creating'):
            if not attrs.get('customer'):
                raise serializers.ValidationError({'customer': 'Choose the customer.'})
            if not attrs.get('lines'):
                raise serializers.ValidationError({'lines': 'Add at least one item.'})
        return attrs


# ── reading ──────────────────────────────────────────────────────────────────────────────────────────────────────────

class OrderLineSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name')
    product_active = serializers.BooleanField(source='product.is_active')
    cans = serializers.SerializerMethodField()
    packs = serializers.SerializerMethodField()

    class Meta:
        model = OrderLine
        fields = ['id', 'product', 'product_name', 'product_active', 'unit', 'quantity', 'rate', 'list_rate', 'discount_pct',
                  'line_discount', 'amount', 'cans', 'packs']

    def get_cans(self, obj):
        return cans_for(obj.quantity) if in_cans(obj.product) else 0

    def get_packs(self, obj):
        return packs_text(obj.quantity) if in_cans(obj.product) else ''


class InvoiceBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Invoice
        fields = ['id', 'number', 'kind', 'invoice_date', 'status', 'subtotal', 'discount', 'freight', 'taxable_value', 'cgst',
                  'sgst', 'igst', 'tax_total', 'round_off', 'total', 'intra_state', 'print_count', 'cancel_reason']


class DispatchSerializer(serializers.ModelSerializer):
    driver_name = serializers.CharField(source='driver.name')
    driver_mobile = serializers.CharField(source='driver.mobile')
    outcome_label = serializers.CharField(source='get_outcome_display')
    fail_reason_label = serializers.CharField(source='get_fail_reason_display')
    trip_number = serializers.CharField(source='trip.number')

    class Meta:
        model = Dispatch
        fields = ['id', 'trip', 'trip_number', 'stop_no', 'trip_no', 'driver', 'driver_name', 'driver_mobile', 'vehicle', 'vehicle_number', 'dispatched_at',
                  'trip_date', 'drop', 'instructions', 'temperature', 'cash_to_collect', 'outcome', 'outcome_label', 'received_by',
                  'delivered_at', 'signed_challan_received', 'fail_reason', 'fail_reason_label',
                  'fail_note']


class CustomerBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Customer
        fields = ['id', 'code', 'name', 'mobile', 'contact_person', 'state_code', 'is_active']


class OrderListSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='customer.name')
    customer_mobile = serializers.CharField(source='customer.mobile')
    area = serializers.SerializerMethodField()
    status_label = serializers.CharField(source='get_status_display')
    invoice_number = serializers.SerializerMethodField()
    items = serializers.SerializerMethodField()
    paid = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    due = serializers.SerializerMethodField()

    class Meta:
        model = SalesOrder
        fields = ['id', 'number', 'order_date', 'required_date', 'customer', 'customer_name', 'customer_mobile', 'area',
                  'delivery_type', 'status', 'status_label', 'po_number', 'approval', 'total', 'deposit', 'cans_out', 'paid', 'due',
                  'invoice_number', 'challan_number', 'items']

    def get_due(self, obj):
        return order_due(obj)

    def get_area(self, obj):
        return obj.delivery_address.area if obj.delivery_address else ''

    def get_invoice_number(self, obj):
        invoice = obj.active_invoice
        return invoice.number if invoice else ''

    def get_items(self, obj):
        from apps.logistics.services import items_short
        return items_short(obj.lines.all())


class OrderDetailSerializer(serializers.ModelSerializer):
    customer = CustomerBriefSerializer()
    delivery_address = DeliveryAddressSerializer()
    lines = OrderLineSerializer(many=True)
    invoices = InvoiceBriefSerializer(many=True)
    dispatches = DispatchSerializer(many=True)
    status_label = serializers.CharField(source='get_status_display')
    delivery_type_label = serializers.CharField(source='get_delivery_type_display')
    created_by_name = serializers.CharField(source='created_by.display_name')
    cancelled_by_name = serializers.SerializerMethodField()
    approved_by_name = serializers.SerializerMethodField()
    can = serializers.SerializerMethodField()
    paid = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    due = serializers.SerializerMethodField()
    payments = serializers.SerializerMethodField()
    cans_counted = serializers.SerializerMethodField()
    customer_account = serializers.SerializerMethodField()

    class Meta:
        model = SalesOrder
        fields = ['id', 'number', 'order_date', 'customer', 'delivery_address', 'required_date', 'delivery_type',
                  'delivery_type_label', 'remarks', 'po_number', 'status', 'status_label', 'subtotal', 'discount', 'freight', 'tax_total',
                  'round_off', 'total', 'challan_number', 'cans_out', 'cans_returned', 'previous_cans', 'deposit', 'cans_counted',
                  'paid', 'due', 'payments', 'customer_account', 'lines', 'invoices', 'dispatches', 'delivered_at',
                  'received_by', 'cancel_reason', 'cancelled_at', 'cancelled_by_name', 'approval', 'credit_limit_seen',
                  'exposure_seen', 'approved_value', 'approved_by_name', 'approved_at',
                  'created_by_name', 'created_at', 'updated_at', 'can']

    def get_cancelled_by_name(self, obj):
        return obj.cancelled_by.display_name if obj.cancelled_by else ''

    def get_approved_by_name(self, obj):
        return obj.approved_by.display_name if obj.approved_by else ''

    def get_can(self, obj):
        return order_actions(obj, self.context['request'].user)

    def get_due(self, obj):
        return order_due(obj)

    def get_payments(self, obj):
        from apps.ledger.serializers import PaymentSerializer
        rows = obj.payments.select_related('received_by_user', 'received_by_driver', 'created_by').order_by('-received_at', '-id')
        return PaymentSerializer(rows, many=True).data

    def get_cans_counted(self, obj):
        return obj.can_entries.exists()

    def get_customer_account(self, obj):
        from apps.ledger.services import customer_balance, customer_cans
        return {**customer_cans(obj.customer), **customer_balance(obj.customer)}   # the whole customer, all orders


class InvoiceLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceLine
        fields = ['position', 'name', 'hsn', 'quantity', 'unit', 'rate', 'discount_pct', 'line_discount', 'amount',
                  'discount_share', 'freight_share',
                  'taxable_value', 'gst_rate', 'cgst', 'sgst', 'igst']


class InvoiceSerializer(serializers.ModelSerializer):
    lines = InvoiceLineSerializer(many=True)
    order_number = serializers.CharField(source='order.number')
    order_id = serializers.IntegerField(source='order.id')
    cancelled_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = ['id', 'number', 'kind', 'invoice_date', 'status', 'title', 'seller', 'buyer', 'footer', 'intra_state', 'po_number',
                  'subtotal', 'discount', 'freight', 'taxable_value', 'cgst', 'sgst', 'igst', 'tax_total', 'round_off',
                  'total', 'total_words', 'tax_words', 'print_count', 'cancel_reason', 'cancelled_at', 'cancelled_by_name',
                  'order_id', 'order_number', 'lines', 'created_at']

    def get_cancelled_by_name(self, obj):
        return obj.cancelled_by.display_name if obj.cancelled_by else ''


class InvoiceListSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='buyer.name')
    order_number = serializers.CharField(source='order.number')

    class Meta:
        model = Invoice
        fields = ['id', 'number', 'kind', 'invoice_date', 'status', 'customer', 'customer_name', 'order', 'order_number',
                  'taxable_value', 'tax_total', 'total', 'print_count', 'cancel_reason']
