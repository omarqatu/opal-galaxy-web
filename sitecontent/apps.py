from django.apps import AppConfig


class SitecontentConfig(AppConfig):
    name = "sitecontent"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from . import admin_guard
        admin_guard.install()
