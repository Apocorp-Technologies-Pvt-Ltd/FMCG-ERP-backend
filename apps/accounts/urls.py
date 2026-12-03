from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register('users', views.UserViewSet, basename='user')

urlpatterns = [
    path('auth/login/', views.LoginView.as_view()),
    path('auth/refresh/', views.RefreshView.as_view()),
    path('auth/logout/', views.LogoutView.as_view()),
    path('auth/me/', views.MeView.as_view()),
    path('auth/password/', views.ChangePasswordView.as_view()),
    path('meta/', views.MetaView.as_view()),
    path('settings/', views.SettingsView.as_view()),
    path('settings/gst/', views.GstSwitchView.as_view()),
    path('settings/gst-log/', views.GstLogView.as_view()),
    path('settings/audit-log/', views.AuditLogView.as_view()),
] + router.urls
