# apps/ledger/models.py — returnable cans, can deposits and payments received.
#
# Cans: the mix goes out in returnable 10-litre cans. Every can given or taken back is one CanEntry line, so the
# number of cans a customer has = cans given − cans taken back, and the deposit held = deposits taken − refunded.
# An order's cans are counted when it is delivered or collected (that is when the cans actually leave the shop).
#
# Payments: money received for orders (and can deposits), by cash or UPI / GPay, and WHO received it — the owner, a
# counter person or a driver (customers sometimes pay into an employee's GPay). The owner marks money handed over.
from django.conf import settings
from django.db import models

from core.models import CompanyModel


class CanEntry(CompanyModel):
    customer = models.ForeignKey('masters.Customer', on_delete=models.PROTECT, related_name='can_entries')
    order = models.ForeignKey('sales.SalesOrder', on_delete=models.PROTECT, null=True, blank=True, related_name='can_entries')
    at = models.DateTimeField()
    cans_out = models.PositiveIntegerField(default=0)        # full cans given to the customer
    cans_in = models.PositiveIntegerField(default=0)         # empty cans taken back
    deposit = models.DecimalField(max_digits=12, decimal_places=2, default=0)   # + taken from customer, − returned
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')

    class Meta:
        ordering = ['-at', '-id']
        verbose_name_plural = 'can entries'
        constraints = [
            # an order's cans are counted once
            models.UniqueConstraint(fields=['order'], condition=models.Q(order__isnull=False), name='one_can_entry_per_order'),
        ]
        indexes = [models.Index(fields=['company', 'customer'], name='can_entry_customer')]


class Payment(CompanyModel):
    CASH, UPI, BANK, CHEQUE = 'cash', 'upi', 'bank', 'cheque'
    MODES = [(CASH, 'Cash'), (UPI, 'UPI / GPay'), (BANK, 'Bank transfer'), (CHEQUE, 'Cheque')]

    customer = models.ForeignKey('masters.Customer', on_delete=models.PROTECT, related_name='payments')
    order = models.ForeignKey('sales.SalesOrder', on_delete=models.PROTECT, null=True, blank=True, related_name='payments')
    dispatch = models.ForeignKey('logistics.Dispatch', on_delete=models.PROTECT, null=True, blank=True, related_name='payments')
    received_at = models.DateTimeField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    mode = models.CharField(max_length=10, choices=MODES, default=CASH)
    received_by_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    received_by_driver = models.ForeignKey('masters.Driver', on_delete=models.PROTECT, null=True, blank=True, related_name='payments')
    reference = models.CharField(max_length=60, blank=True)   # UPI transaction id, cheque number …
    note = models.CharField(max_length=200, blank=True)

    handed_over = models.BooleanField(default=False)          # the money has reached the owner
    handed_over_at = models.DateTimeField(null=True, blank=True)
    handed_over_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')

    voided = models.BooleanField(default=False)               # entered by mistake (never deleted)
    void_reason = models.CharField(max_length=200, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')

    class Meta:
        ordering = ['-received_at', '-id']
        permissions = [('void_payment', 'Can cancel a payment entry'),
                       ('hand_over_payment', 'Can see money with staff and mark it received')]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='payment_amount_positive'),
            models.CheckConstraint(condition=models.Q(received_by_user__isnull=False) | models.Q(received_by_driver__isnull=False),
                                   name='payment_has_receiver'),
        ]
        indexes = [models.Index(fields=['company', 'received_at'], name='payment_date'),
                   models.Index(fields=['company', 'customer'], name='payment_customer')]

    @property
    def receiver_key(self):
        return f'user:{self.received_by_user_id}' if self.received_by_user_id else f'driver:{self.received_by_driver_id}'

    @property
    def receiver_name(self):
        if self.received_by_user_id:
            return self.received_by_user.display_name
        return f'{self.received_by_driver.name} (driver)'
