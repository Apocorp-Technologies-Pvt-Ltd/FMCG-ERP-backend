from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register('orders', views.OrderViewSet, basename='order')
router.register('invoices', views.InvoiceViewSet, basename='invoice')

urlpatterns = router.urls
