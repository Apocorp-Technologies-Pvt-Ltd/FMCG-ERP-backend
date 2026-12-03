# apps/ledger/admin.py — payments and the returnable-can ledger in the Django admin: view and search only. Money and
# cans are recorded through the app, which applies the limits (never more than due, never more empties than held).
from django.contrib import admin

from core.admin import ReadOnlyAdmin

from .models import CanEntry, Payment


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = ('received_at', 'company', 'customer', 'order', 'amount', 'mode', 'received_by', 'handed_over', 'voided')
    list_filter = ('company', 'mode', 'handed_over', 'voided')
    search_fields = ('customer__name', 'order__number', 'reference')
    date_hierarchy = 'received_at'
    list_select_related = ('company', 'customer', 'order', 'received_by_user', 'received_by_driver')

    @admin.display(description='received by')
    def received_by(self, obj):
        person = obj.received_by_user or obj.received_by_driver
        return getattr(person, 'display_name', None) or getattr(person, 'name', '') or '—'


@admin.register(CanEntry)
class CanEntryAdmin(ReadOnlyAdmin):
    list_display = ('at', 'company', 'customer', 'order', 'cans_out', 'cans_in', 'deposit', 'note')
    list_filter = ('company',)
    search_fields = ('customer__name', 'order__number', 'note')
    date_hierarchy = 'at'
    list_select_related = ('company', 'customer', 'order')
