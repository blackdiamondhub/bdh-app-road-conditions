from django.apps import AppConfig


class RoadConditionsConfig(AppConfig):
    name = "road_conditions"
    verbose_name = "Road Conditions"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        # The feed poller runs only in the app's own server process (never in
        # manage.py commands, tests or the hub process); see worker.should_start.
        from . import worker

        worker.maybe_start()
