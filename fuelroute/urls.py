"""URL configuration for the fuelroute project."""
from django.contrib import admin
from django.urls import include, path

from routing.views import MapView

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', MapView.as_view(), name='map'),
    path('api/', include('routing.urls')),
]
