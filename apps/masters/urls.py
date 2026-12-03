from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register('customers', views.CustomerViewSet, basename='customer')
router.register('products', views.ProductViewSet, basename='product')
router.register('drivers', views.DriverViewSet, basename='driver')
router.register('vehicles', views.VehicleViewSet, basename='vehicle')

urlpatterns = router.urls
