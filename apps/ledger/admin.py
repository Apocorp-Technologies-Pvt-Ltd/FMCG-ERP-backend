# apps/ledger/admin.py — payments, hand-overs, expenses and the returnable-can ledger in the Django admin: view and
# search only. Money and cans are recorded through the app, which applies the limits (never more than due, never more
# empties than held, never more taken from a person than they hold).
from django.contrib import admin

from core.admin import ReadOnlyAdmin

from .models import CanEntry, Expense, ExpenseCategory, HandOver, Payment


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


@admin.register(HandOver)
class HandOverAdmin(ReadOnlyAdmin):
    list_display = ('at', 'company', 'kind', 'holder', 'amount', 'received_by', 'note', 'voided')
    list_filter = ('company', 'kind', 'voided')
    search_fields = ('holder_user__full_name', 'holder_driver__name', 'note')
    date_hierarchy = 'at'
    list_select_related = ('company', 'holder_user', 'holder_driver', 'received_by')

    @admin.display(description='staff / driver')
    def holder(self, obj):
        return obj.holder_name or '—'


@admin.register(Expense)
class ExpenseAdmin(ReadOnlyAdmin):
    list_display = ('spent_on', 'number', 'company', 'category', 'paid_to', 'amount', 'paid_from', 'holder', 'voided')
    list_filter = ('company', 'paid_from', 'voided')
    search_fields = ('number', 'paid_to', 'note', 'reference')
    date_hierarchy = 'spent_on'
    list_select_related = ('company', 'category', 'holder_user', 'holder_driver')
    exclude = ('bill',)                       # the photo is a long data URL: open it in the app

    @admin.display(description='paid from (person)')
    def holder(self, obj):
        return obj.holder_name or '—'


@admin.register(ExpenseCategory)
class ExpenseCategoryAdmin(ReadOnlyAdmin):
    list_display = ('name', 'company', 'is_active')
    list_filter = ('company', 'is_active')
    search_fields = ('name',)
