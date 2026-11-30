from django.urls import path

from .views import NextTrackView

urlpatterns = [path("next-track", NextTrackView.as_view(), name="next-track")]
