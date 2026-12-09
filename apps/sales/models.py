# apps/sales/models.py — sales orders and invoices.
#
# An invoice is a frozen copy: seller, buyer, lines, tax and totals are written once when it is issued, so a
# reprint always shows it exactly as first issued, whatever changes later in settings, customers or products.
from django.conf import settings
from django.db import models

from core.models import CompanyModel


class SalesOrder(CompanyModel):
    CONFIRMED, INVOICED, OUT, DELIVERED, NOT_DELIVERED, CANCELLED = (
        'confirmed', 'invoiced', 'out_for_delivery', 'delivered', 'not_delivered', 'cancelled')
    STATUSES = [(CONFIRMED, 'Confirmed'), (INVOICED, 'Invoiced'), (OUT, 'Out for delivery'),
                (DELIVERED, 'Delivered'), (NOT_DELIVERED, 'Not delivered'), (CANCELLED, 'Cancelled')]
    DELIVERY, PICKUP = 'delivery', 'pickup'
    DELIVERY_TYPES = [(DELIVERY, 'Our delivery'), (PICKUP, 'Customer pickup')]
    AWAITING, APPROVED = 'awaiting', 'approved'
    APPROVALS = [('', 'Not needed'), (AWAITING, 'Waiting for approval'), (APPROVED, 'Approved over the credit limit')]

    number = models.CharField(max_length=20)
    order_date = models.DateField()
    customer = models.ForeignKey('masters.Customer', on_delete=models.PROTECT, related_name='orders')
    delivery_address = models.ForeignKey('masters.DeliveryAddress', on_delete=models.PROTECT, null=True, blank=True,
                                         related_name='orders')
    required_date = models.DateField()
    delivery_type = models.CharField(max_length=10, choices=DELIVERY_TYPES, default=DELIVERY)
    remarks = models.CharField(max_length=300, blank=True)
    po_number = models.CharField(max_length=30, blank=True)          # the customer's purchase order number
    status = models.CharField(max_length=20, choices=STATUSES, default=CONFIRMED)

    # totals as the order screen showed them (the invoice keeps its own frozen copy)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    freight = models.DecimalField(max_digits=12, decimal_places=2, default=0)      # freight / transport charged on the bill
    tax_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    round_off = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    challan_number = models.CharField(max_length=20, blank=True)     # given at the first dispatch

    # returnable cans (counted in apps/ledger when the order is delivered or collected)
    cans_out = models.PositiveIntegerField(default=0)                # full cans going with this order
    cans_returned = models.PositiveIntegerField(default=0)           # empty cans taken back with it
    previous_cans = models.PositiveIntegerField(default=0)           # old untracked cans included in cans_returned (0 deposit refunded)
    deposit = models.DecimalField(max_digits=12, decimal_places=2, default=0)   # + taken, − given back (not part of the bill)

    # how it ended
    delivered_at = models.DateTimeField(null=True, blank=True)
    received_by = models.CharField(max_length=80, blank=True)
    cancel_reason = models.CharField(max_length=300, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')

    # credit limit (the client's SOP: warn and ask management). '' = within the limit, or the customer has none.
    approval = models.CharField(max_length=10, choices=APPROVALS, default='', blank=True)
    credit_limit_seen = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)  # the limit when checked
    exposure_seen = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)      # what they would owe then
    approved_value = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)     # bill + deposit approved
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-order_date', '-id']
        constraints = [models.UniqueConstraint(fields=['company', 'number'], name='uniq_order_number')]
        indexes = [
            models.Index(fields=['company', 'status'], name='order_status'),
            models.Index(fields=['company', 'order_date'], name='order_date'),
            models.Index(fields=['company', 'required_date'], name='order_required_date'),
        ]
        # beyond view / add / change (core/permissions.py says what each covers in the app)
        permissions = [
            ('change_rate', 'Can type a rate other than the usual rate'),
            ('give_discount', 'Can give a discount'),
            ('backdate_salesorder', 'Can enter or change the order date (back-date)'),
            ('change_dispatched_salesorder', 'Can change the items of a dispatched order'),
            ('cancel_salesorder', 'Can cancel orders'),
            ('approve_credit', "Can approve orders over a customer's credit limit"),
        ]

    def __str__(self):
        return self.number

    @property
    def active_invoice(self):
        return next((i for i in self.invoices.all() if i.status == Invoice.ACTIVE), None)


class OrderLine(models.Model):
    order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name='lines')
    position = models.PositiveSmallIntegerField(default=0)
    product = models.ForeignKey('masters.Product', on_delete=models.PROTECT, related_name='+')
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=6)
    rate = models.DecimalField(max_digits=12, decimal_places=2)
    list_rate = models.DecimalField(max_digits=12, decimal_places=2)   # what pre-filled (customer or default rate)
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)    # discount on this line, %
    line_discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)  # that discount in ₹
    amount = models.DecimalField(max_digits=14, decimal_places=2)    # quantity × rate − line discount

    class Meta:
        ordering = ['position', 'id']
        constraints = [models.UniqueConstraint(fields=['order', 'product'], name='uniq_order_product')]


class Invoice(CompanyModel):
    PLAIN, TAX = 'plain', 'tax'
    KINDS = [(PLAIN, 'Invoice'), (TAX, 'Tax invoice')]
    ACTIVE, CANCELLED = 'active', 'cancelled'
    STATUSES = [(ACTIVE, 'Active'), (CANCELLED, 'Cancelled')]

    order = models.ForeignKey(SalesOrder, on_delete=models.PROTECT, related_name='invoices')
    customer = models.ForeignKey('masters.Customer', on_delete=models.PROTECT, related_name='invoices')
    number = models.CharField(max_length=16)
    kind = models.CharField(max_length=5, choices=KINDS)
    invoice_date = models.DateField()
    status = models.CharField(max_length=10, choices=STATUSES, default=ACTIVE)

    # frozen copy for printing
    title = models.CharField(max_length=30)
    seller = models.JSONField()
    buyer = models.JSONField()
    footer = models.JSONField(default=dict)
    intra_state = models.BooleanField(default=True)
    po_number = models.CharField(max_length=30, blank=True)

    subtotal = models.DecimalField(max_digits=14, decimal_places=2)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    freight = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    taxable_value = models.DecimalField(max_digits=14, decimal_places=2)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    tax_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    round_off = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2)
    total_words = models.CharField(max_length=300)
    tax_words = models.CharField(max_length=300, blank=True)

    print_count = models.PositiveIntegerField(default=0)
    cancel_reason = models.CharField(max_length=300, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')

    class Meta:
        ordering = ['-invoice_date', '-id']
        constraints = [
            models.UniqueConstraint(fields=['company', 'number'], name='uniq_invoice_number'),
            # one order never has two live invoices, even if two tablets press "Print invoice" together
            models.UniqueConstraint(fields=['order'], condition=models.Q(status='active'), name='one_active_invoice_per_order'),
        ]
        permissions = [('print_invoice', 'Can print and reprint invoices'), ('cancel_invoice', 'Can cancel invoices')]
        indexes = [models.Index(fields=['company', 'invoice_date'], name='invoice_date')]

    def __str__(self):
        return self.number


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name='lines')
    position = models.PositiveSmallIntegerField()
    product = models.ForeignKey('masters.Product', on_delete=models.PROTECT, related_name='+')
    name = models.CharField(max_length=120)
    hsn = models.CharField(max_length=8, blank=True)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=6)
    rate = models.DecimalField(max_digits=12, decimal_places=2)
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    line_discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    discount_share = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    freight_share = models.DecimalField(max_digits=12, decimal_places=2, default=0)   # its part of the freight (taxed with it)
    taxable_value = models.DecimalField(max_digits=14, decimal_places=2)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        ordering = ['position', 'id']
