from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register('payments', views.PaymentViewSet, basename='payment')
router.register('hand-overs', views.HandOverViewSet, basename='hand-over')
router.register('expenses', views.ExpenseViewSet, basename='expense')
router.register('expense-categories', views.ExpenseCategoryViewSet, basename='expense-category')

urlpatterns = [
    path('customers/<int:pk>/cans/', views.CustomerCansView.as_view()),
    path('cans/adjust/', views.CanAdjustView.as_view()),
] + router.urls
