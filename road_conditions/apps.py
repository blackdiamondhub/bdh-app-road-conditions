from django.apps import AppConfig


class RoadConditionsConfig(AppConfig):
    name = "road_conditions"
    verbose_name = "Road Conditions"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        # The WSDOT code rides in a query string that urllib3 logs at DEBUG:
        # scrub every log record in this process before any handler sees it.
        from . import redact

        redact.install()

        # The feed poller runs only in the app's own server process (never in
        # manage.py commands, tests or the hub process); see worker.should_start.
        from . import worker

        worker.maybe_start()
