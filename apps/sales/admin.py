# apps/sales/admin.py — orders and invoices in the Django admin: view and search only. An invoice is a frozen copy
# with a number in a series; it is changed only through the app (the owner cancels it with a reason).
from django.contrib import admin

from core.admin import ReadOnlyAdmin, ReadOnlyInline

from .models import Invoice, InvoiceLine, OrderLine, SalesOrder


class OrderLineInline(ReadOnlyInline):
    model = OrderLine
    fields = ('position', 'product', 'quantity', 'unit', 'rate', 'list_rate', 'amount')


class InvoiceLineInline(ReadOnlyInline):
    model = InvoiceLine
    fields = ('position', 'name', 'hsn', 'quantity', 'unit', 'rate', 'amount', 'discount_share', 'freight_share',
              'taxable_value', 'gst_rate', 'cgst', 'sgst', 'igst')


@admin.register(SalesOrder)
class SalesOrderAdmin(ReadOnlyAdmin):
    list_display = ('number', 'company', 'order_date', 'customer', 'delivery_type', 'status', 'total', 'deposit',
                    'cans_out', 'cans_returned')
    list_filter = ('company', 'status', 'delivery_type', 'approval')
    search_fields = ('number', 'customer__name', 'challan_number')
    date_hierarchy = 'order_date'
    list_select_related = ('company', 'customer')
    inlines = [OrderLineInline]


@admin.register(Invoice)
class InvoiceAdmin(ReadOnlyAdmin):
    list_display = ('number', 'company', 'invoice_date', 'kind', 'status', 'customer', 'freight', 'tax_total', 'total',
                    'print_count')
    list_filter = ('company', 'kind', 'status')
    search_fields = ('number', 'customer__name', 'order__number')
    date_hierarchy = 'invoice_date'
    list_select_related = ('company', 'customer')
    inlines = [InvoiceLineInline]
