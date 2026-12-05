from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="road_conditions_index"),
    path("settings/", views.settings_page, name="road_conditions_settings"),
]