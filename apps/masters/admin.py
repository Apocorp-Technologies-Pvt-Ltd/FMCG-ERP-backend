# apps/masters/admin.py — customers, products, rates, drivers and vehicles in the Django admin: view and search only.
# They are changed in the app, which checks them (mobile numbers, GSTIN, rates, one company never sees another's).
from django.contrib import admin

from core.admin import ReadOnlyAdmin, ReadOnlyInline

from .models import Customer, CustomerRate, DeliveryAddress, Driver, Product, Vehicle


class DeliveryAddressInline(ReadOnlyInline):
    model = DeliveryAddress
    fields = ('label', 'address', 'landmark', 'area', 'receiver_name', 'receiver_mobile', 'is_default', 'is_active')


@admin.register(Customer)
class CustomerAdmin(ReadOnlyAdmin):
    list_display = ('code', 'name', 'company', 'mobile', 'contact_person', 'credit_limit', 'is_active')
    list_filter = ('company', 'is_active')
    search_fields = ('code', 'name', 'mobile', 'contact_person')
    list_select_related = ('company',)
    inlines = [DeliveryAddressInline]


@admin.register(Product)
class ProductAdmin(ReadOnlyAdmin):
    list_display = ('code', 'name', 'company', 'unit', 'returnable_can', 'default_rate', 'gst_rate', 'is_active')
    list_filter = ('company', 'unit', 'returnable_can', 'is_active')
    search_fields = ('code', 'name')
    list_select_related = ('company',)


@admin.register(CustomerRate)
class CustomerRateAdmin(ReadOnlyAdmin):
    list_display = ('customer', 'product', 'rate', 'updated_at')
    list_filter = ('customer__company',)
    search_fields = ('customer__name', 'product__name')
    list_select_related = ('customer', 'product')


@admin.register(Driver)
class DriverAdmin(ReadOnlyAdmin):
    list_display = ('name', 'company', 'mobile', 'is_active')
    list_filter = ('company', 'is_active')
    search_fields = ('name', 'mobile')
    list_select_related = ('company',)


@admin.register(Vehicle)
class VehicleAdmin(ReadOnlyAdmin):
    list_display = ('number', 'company', 'description', 'is_active')
    list_filter = ('company', 'is_active')
    search_fields = ('number',)
    list_select_related = ('company',)
