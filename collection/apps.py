from django.apps import AppConfig
from django.utils.translation import pgettext_lazy


class CollectionConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "collection"
    verbose_name = pgettext_lazy("app name", "Collection")

    def ready(self):
        from . import signals  # noqa: F401
