from django.urls import path

from . import settings_views, views

urlpatterns = [
    path("", views.index, name="road_conditions_index"),
    path("body/", views.fragment, name="road_conditions_body"),
    path("cam/<str:cam_id>", views.camera, name="road_conditions_cam"),
    path("settings/", settings_views.settings_page, name="road_conditions_settings"),
    path("settings/search", settings_views.search, name="road_conditions_search"),
    path("settings/preview", settings_views.preview, name="road_conditions_preview"),
    path("settings/save", settings_views.save, name="road_conditions_save"),
    path("settings/rebuild", settings_views.rebuild, name="road_conditions_rebuild"),
    path("settings/delete", settings_views.delete, name="road_conditions_delete"),
    path("settings/wsdot", settings_views.wsdot_code, name="road_conditions_wsdot"),
    path("settings/key/<slug:source>", settings_views.provider_key, name="road_conditions_key"),
]
