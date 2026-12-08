# apps/ledger/models.py — returnable cans, can deposits and payments received.
#
# Cans: the mix goes out in returnable 10-litre cans. Every can given or taken back is one CanEntry line, so the
# number of cans a customer has = cans given − cans taken back, and the deposit held = deposits taken − refunded.
# An order's cans are counted when it is delivered or collected (that is when the cans actually leave the shop).
#
# Payments: money received for orders (and can deposits), by cash or UPI / GPay, and WHO received it — the owner, a
# counter person or a driver (customers sometimes pay into an employee's GPay).
#
# Money with staff (7 Dec 2026): what a counter person or driver collected and still holds is a running balance —
#   collected (their live payments)  −  handed over to the owner  −  paid out (Expense)  +  paid back by the owner
# A hand-over can be part of the balance. Staff and drivers may pay a bill from their own pocket: the balance then goes
# below zero = what the business owes them, cleared by their next collections or by the owner paying them back.
# Each payment's `settled` says how much of it is accounted for, oldest first (services.settle), so the Payments list
# can still say which receipts have reached the owner.
#
# Expenses: the business's other spending (diesel, repairs, vendors, rent …), paid from office cash, the bank, UPI, or
# a staff member's / driver's collection. Never deleted: cancelled with a reason, which gives the money back.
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

    to_owner = models.BooleanField(default=False)             # the owner received it: never with staff
    settled = models.DecimalField(max_digits=12, decimal_places=2, default=0)   # accounted for: handed over or paid out
    handed_over = models.BooleanField(default=False)          # all of it is accounted for (settled = amount)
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
            models.CheckConstraint(condition=models.Q(settled__gte=0) & models.Q(settled__lte=models.F('amount')),
                                   name='payment_settled_within_amount'),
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


# ── money with staff and expenses ────────────────────────────────────────────────────────────────────────────────────

class HolderMixin(models.Model):
    """Whose collected money this is: a counter person (a login that is not the owner) or a driver — exactly one."""
    holder_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    holder_driver = models.ForeignKey('masters.Driver', on_delete=models.PROTECT, null=True, blank=True, related_name='+')

    class Meta:
        abstract = True

    @property
    def holder_key(self):
        if self.holder_user_id:
            return f'user:{self.holder_user_id}'
        return f'driver:{self.holder_driver_id}' if self.holder_driver_id else ''

    @property
    def holder_name(self):
        if self.holder_user_id:
            return self.holder_user.display_name
        return f'{self.holder_driver.name} (driver)' if self.holder_driver_id else ''


class VoidMixin(models.Model):
    voided = models.BooleanField(default=False)               # entered by mistake (never deleted)
    void_reason = models.CharField(max_length=200, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')

    class Meta:
        abstract = True


class HandOver(CompanyModel, HolderMixin, VoidMixin):
    """Money passing between the owner and a counter person or driver: handed over to the owner (all they held, or
    part of it), or paid back by the owner (what they had paid from their own pocket)."""
    TO_OWNER, PAID_BACK = 'to_owner', 'paid_back'
    KINDS = [(TO_OWNER, 'Handed over to the owner'), (PAID_BACK, 'Paid back by the owner')]

    kind = models.CharField(max_length=10, choices=KINDS, default=TO_OWNER)
    at = models.DateTimeField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')  # owner's side
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')

    class Meta:
        ordering = ['-at', '-id']
        verbose_name = 'hand-over'
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='handover_amount_positive'),
            models.CheckConstraint(condition=(models.Q(holder_user__isnull=False, holder_driver__isnull=True)
                                              | models.Q(holder_user__isnull=True, holder_driver__isnull=False)),
                                   name='handover_one_holder'),
        ]
        indexes = [models.Index(fields=['company', 'at'], name='handover_date')]


class ExpenseCategory(CompanyModel):
    """What the money was spent on. Each company starts with the usual ones (services.DEFAULT_CATEGORIES); the owner
    adds more, renames them or switches them off (never deleted — old expenses keep their category)."""
    name = models.CharField(max_length=60)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'expense categories'
        constraints = [models.UniqueConstraint(fields=['company', 'name'], name='one_expense_category_name')]

    def __str__(self):
        return self.name


class Expense(CompanyModel, HolderMixin, VoidMixin):
    OFFICE, BANK, UPI, STAFF = 'office', 'bank', 'upi', 'staff'
    PAID_FROM = [(OFFICE, 'Office cash'), (BANK, 'Bank transfer'), (UPI, 'UPI / GPay'),
                 (STAFF, 'Staff / driver')]                # their collection, or their own pocket

    number = models.CharField(max_length=20)                  # EXP/26-27/0001
    spent_on = models.DateField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    category = models.ForeignKey(ExpenseCategory, on_delete=models.PROTECT, related_name='expenses')
    paid_to = models.CharField(max_length=100)                # the vendor, shop or person paid
    paid_from = models.CharField(max_length=10, choices=PAID_FROM, default=OFFICE)
    reference = models.CharField(max_length=60, blank=True)   # bill number, UPI transaction id …
    note = models.CharField(max_length=200, blank=True)
    bill = models.TextField(blank=True)                       # photo of the bill: a data: URL, at most 400 KB
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')

    class Meta:
        ordering = ['-spent_on', '-id']
        permissions = [('void_expense', 'Can cancel an expense entry'),
                       ('pay_from_others', "Can record an expense paid by a driver or another person")]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='expense_amount_positive'),
            models.UniqueConstraint(fields=['company', 'number'], name='one_expense_number'),
            # paid from a collection = exactly one holder; any other way = no holder
            models.CheckConstraint(condition=(models.Q(paid_from='staff', holder_user__isnull=False, holder_driver__isnull=True)
                                              | models.Q(paid_from='staff', holder_user__isnull=True, holder_driver__isnull=False)
                                              | (~models.Q(paid_from='staff') & models.Q(holder_user__isnull=True,
                                                                                          holder_driver__isnull=True))),
                                   name='expense_holder_matches_paid_from'),
        ]
        indexes = [models.Index(fields=['company', 'spent_on'], name='expense_date')]
