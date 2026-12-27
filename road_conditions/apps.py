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
        # In the SDK runtime it starts here, before the runtime's migrate, and
        # waits for this post_migrate before it touches the database.
        from django.db.models.signals import post_migrate

        from . import worker

        post_migrate.connect(worker.migrated, sender=self, dispatch_uid="road_conditions.worker.migrated")
        worker.maybe_start()
