# apps/logistics/admin.py — trips and their stops in the Django admin: view and search only.
from django.contrib import admin

from core.admin import ReadOnlyAdmin

from .models import Dispatch, Trip


@admin.register(Trip)
class TripAdmin(ReadOnlyAdmin):
    list_display = ('number', 'company', 'trip_date', 'driver', 'vehicle_number', 'status', 'back_at')
    list_filter = ('company', 'status', 'driver')
    search_fields = ('number', 'vehicle_number', 'driver__name')
    date_hierarchy = 'trip_date'
    list_select_related = ('company', 'driver')


@admin.register(Dispatch)
class DispatchAdmin(ReadOnlyAdmin):
    list_display = ('order', 'trip', 'stop_no', 'trip_no', 'company', 'trip_date', 'driver', 'vehicle_number', 'outcome',
                    'cash_to_collect')
    list_filter = ('company', 'outcome', 'driver')
    search_fields = ('order__number', 'order__customer__name', 'vehicle_number')
    date_hierarchy = 'trip_date'
    list_select_related = ('company', 'order', 'driver', 'trip')
