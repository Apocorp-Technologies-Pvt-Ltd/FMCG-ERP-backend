# apps/logistics/models.py — a Trip is one vehicle going out with one driver and many orders (the client sends about
# 20 orders at a time, by area), with one driver's delivery sheet. Each order on it is a Dispatch (a stop). A failed
# delivery is sent again on a later trip as the order's next attempt on the same challan number ("Trip 2"), so the
# history of every attempt stays.
from django.conf import settings
from django.db import models

from core.models import CompanyModel


class Trip(CompanyModel):
    OUT, BACK = 'out', 'back'
    STATUSES = [(OUT, 'Out'), (BACK, 'Back')]

    number = models.CharField(max_length=20)                         # DS/26-27/0001 — the delivery sheet number
    trip_date = models.DateField()
    dispatched_at = models.DateTimeField()
    driver = models.ForeignKey('masters.Driver', on_delete=models.PROTECT, related_name='trips')
    vehicle = models.ForeignKey('masters.Vehicle', on_delete=models.PROTECT, null=True, blank=True, related_name='trips')
    vehicle_number = models.CharField(max_length=20, blank=True)
    instructions = models.CharField(max_length=300, blank=True)
    temperature = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)   # product °C at loading
    status = models.CharField(max_length=10, choices=STATUSES, default=OUT)                 # back = every stop recorded
    back_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')

    class Meta:
        ordering = ['-dispatched_at', '-id']
        verbose_name = 'trip (delivery sheet)'
        verbose_name_plural = 'trips (delivery sheets)'
        constraints = [models.UniqueConstraint(fields=['company', 'number'], name='uniq_trip_number')]
        indexes = [models.Index(fields=['company', 'trip_date'], name='trip_day')]

    def __str__(self):
        return self.number


class Dispatch(CompanyModel):
    PENDING, DELIVERED, NOT_DELIVERED = 'pending', 'delivered', 'not_delivered'
    OUTCOMES = [(PENDING, 'Out for delivery'), (DELIVERED, 'Delivered'), (NOT_DELIVERED, 'Not delivered')]
    FAIL_REASONS = [('shop_closed', 'Shop closed'), ('not_reachable', 'Customer not reachable'),
                    ('refused', 'Refused'), ('wrong_address', 'Wrong address'), ('other', 'Other')]

    order = models.ForeignKey('sales.SalesOrder', on_delete=models.PROTECT, related_name='dispatches')
    trip = models.ForeignKey(Trip, on_delete=models.PROTECT, related_name='stops')
    stop_no = models.PositiveSmallIntegerField(default=1)            # its line on the delivery sheet
    trip_no = models.PositiveSmallIntegerField(default=1)            # the order's attempt: 1, then 2 after a failed delivery
    driver = models.ForeignKey('masters.Driver', on_delete=models.PROTECT, related_name='dispatches')
    vehicle = models.ForeignKey('masters.Vehicle', on_delete=models.PROTECT, null=True, blank=True, related_name='dispatches')
    vehicle_number = models.CharField(max_length=20, blank=True)     # as printed (picked or typed)
    dispatched_at = models.DateTimeField()
    trip_date = models.DateField()                                   # the day's trip sheet this stop belongs to
    drop = models.JSONField()                                        # drop details printed on the challan
    items = models.JSONField(default=list)                           # what went on this trip: [{name, quantity, unit}]
    area = models.CharField(max_length=60, blank=True)               # trip sheet sort order
    instructions = models.CharField(max_length=300, blank=True)
    temperature = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)  # product °C at loading, on the challan
    cash_to_collect = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    # the delivery sheet's money columns, as they were when the trip went out
    bill_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)       # bill + can deposit
    paid_before = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)       # paid on it already
    previous_balance = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)  # the customer's other dues

    outcome = models.CharField(max_length=15, choices=OUTCOMES, default=PENDING)
    received_by = models.CharField(max_length=80, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    signed_challan_received = models.BooleanField(default=False)
    fail_reason = models.CharField(max_length=20, choices=FAIL_REASONS, blank=True)
    fail_note = models.CharField(max_length=300, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    recorded_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')

    class Meta:
        ordering = ['-dispatched_at', '-id']
        verbose_name = 'delivery trip'
        verbose_name_plural = 'delivery trips'
        constraints = [
            models.UniqueConstraint(fields=['order', 'trip_no'], name='uniq_trip_per_order'),
            # an order is never on two open trips at once
            models.UniqueConstraint(fields=['order'], condition=models.Q(outcome='pending'), name='one_open_trip_per_order'),
        ]
        indexes = [models.Index(fields=['company', 'trip_date', 'driver'], name='dispatch_trip_sheet')]

    def __str__(self):
        return f'{self.order_id} trip {self.trip_no}'
