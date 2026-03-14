from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _

from im_wrapper_poc.plugin_config import get_ttl_config
from im_wrapper_poc.cache import cache_manager

PLUGIN_NAME = "im_wrapper_poc"


class Im_wrapper_pocConfig(AppConfig):
    name = PLUGIN_NAME
    verbose_name = _("Care IM Wrapper")

    def ready(self):
        """
        Initialize the plugin when Django starts.

        Sets up:
        - Signal handlers
        - Cache TTL configuration
        """
        import im_wrapper_poc.signals  # noqa F401

        # Initialize cache manager with TTL configuration from plugin config
        try:
            ttl_config = get_ttl_config()
            for query_type, ttl in ttl_config.items():
                cache_manager.set_ttl(query_type, ttl)
        except Exception:
            # Use default TTLs if configuration fails
            pass
