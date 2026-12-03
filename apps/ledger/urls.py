from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register('payments', views.PaymentViewSet, basename='payment')

urlpatterns = [
    path('customers/<int:pk>/cans/', views.CustomerCansView.as_view()),
    path('cans/adjust/', views.CanAdjustView.as_view()),
] + router.urls
