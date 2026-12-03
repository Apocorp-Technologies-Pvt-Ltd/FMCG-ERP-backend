# core/admin.py — shared pieces of the Django admin, and the logs.
# Orders, invoices, payments, cans and logs are written by the app with its own checks (numbering, frozen invoices,
# payment limits, can balances). In the admin they can be looked at and searched, never added, changed or deleted.
from django.contrib import admin

from .models import AuditLog, Sequence


class ReadOnlyAdmin(admin.ModelAdmin):
    list_per_page = 50
    actions = None

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnlyInline(admin.TabularInline):
    extra = 0
    can_delete = False
    show_change_link = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(ReadOnlyAdmin):
    list_display = ('at', 'company', 'user', 'action', 'target', 'label')
    list_filter = ('company', 'action')
    search_fields = ('label', 'target', 'user__username')
    date_hierarchy = 'at'
    list_select_related = ('company', 'user')


@admin.register(Sequence)
class SequenceAdmin(ReadOnlyAdmin):
    list_display = ('company', 'series', 'fy', 'last')
    list_filter = ('company', 'series')
    list_select_related = ('company',)
