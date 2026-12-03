from django.urls import path

from . import views

urlpatterns = [
    path('orders/<int:pk>/dispatch/', views.DispatchOrderView.as_view()),
    path('orders/<int:pk>/delivery/', views.DeliveryView.as_view()),
    path('orders/<int:pk>/challan/', views.ChallanView.as_view()),
    path('orders/<int:pk>/challan/pdf/', views.ChallanPdfView.as_view()),
    path('dispatch/board/', views.DispatchBoardView.as_view()),
    path('trips/', views.TripsView.as_view()),
    path('trips/<int:pk>/', views.TripDetailView.as_view()),
    path('trips/<int:pk>/results/', views.TripResultsView.as_view()),
    path('trips/<int:pk>/sheet/', views.TripSheetView.as_view()),
]
