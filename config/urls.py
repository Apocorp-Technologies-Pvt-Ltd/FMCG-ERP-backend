from django.conf import settings
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('api/', include('apps.accounts.urls')),
    path('api/', include('apps.masters.urls')),
    path('api/', include('apps.sales.urls')),
    path('api/', include('apps.logistics.urls')),
    path('api/', include('apps.ledger.urls')),
    path('api/', include('apps.reports.urls')),
]

# Django admin (system administration). Off on the server unless ADMIN_URL is set (config/settings.py).
if settings.ADMIN_URL:
    urlpatterns.append(path(settings.ADMIN_URL, admin.site.urls))
