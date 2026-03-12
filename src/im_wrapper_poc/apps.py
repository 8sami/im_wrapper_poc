from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _

PLUGIN_NAME = "im_wrapper_poc"


class Im_wrapper_pocConfig(AppConfig):
    name = PLUGIN_NAME
    verbose_name = _("Im_wrapper_poc")

    def ready(self):
        import im_wrapper_poc.signals  # noqa F401
