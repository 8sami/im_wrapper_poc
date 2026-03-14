"""
Signals for IM Wrapper Plugin.

Handles Django signals for cache invalidation and session cleanup.
"""

import logging

from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver

from care.emr.models.patient import Patient
from im_wrapper_poc.cache import cache_manager
from im_wrapper_poc.tasks import clear_user_cache_task

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Patient)
def handle_patient_updated(sender, instance, created, **kwargs):
    """
    Handle patient updates - clear cache for affected patient.

    This ensures that when patient data is updated in Care,
    the cached data in IM wrapper is invalidated.
    """
    try:
        user_id = str(instance.external_id)
        # Clear cache asynchronously
        clear_user_cache_task.delay(user_id)
        logger.debug("Cleared cache for patient %s after update", user_id)
    except Exception as e:
        logger.error("Error clearing cache for patient: %s", e)
