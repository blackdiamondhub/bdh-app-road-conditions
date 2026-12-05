from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="road_conditions_index"),
    path("body/", views.fragment, name="road_conditions_body"),
    path("cam/<str:cam_id>", views.camera, name="road_conditions_cam"),
    path("settings/", views.settings_page, name="road_conditions_settings"),
]
