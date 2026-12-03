from django.urls import path

from . import views

urlpatterns = [
    path('home/', views.HomeView.as_view()),
    path('reports/', views.ReportListView.as_view()),
    path('reports/<slug:name>/', views.ReportView.as_view()),
]
