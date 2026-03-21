"""
Caching layer for IM Wrapper Plugin.

Provides Redis-backed caching with TTL management for different data types.
Cache keys are structured as: im_wrapper:{user_id}:{query_type}
"""

import json
import logging
from typing import Any

from django.core.cache import cache
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# Cache key templates
CACHE_KEY_TEMPLATE = "im_wrapper:data:{user_id}:{patient_id}:{query_type}"
CACHE_METADATA_KEY_TEMPLATE = "im_wrapper:meta:{user_id}:{patient_id}:{query_type}"

# Default TTL values (in seconds) for different data types
DEFAULT_TTLS = {
    "records": 60,         # 1 minute
    "medications": 30,     # 30 seconds
    "encounters": 30,      # 30 seconds
    "default": 30,         # 30 seconds default
}


class CacheManager:
    """
    Manages caching for IM Wrapper data.

    Provides methods to cache and retrieve data with configurable TTLs
    per data type. Includes validation and metadata tracking.
    """

    def __init__(self, ttls: dict[str, int] | None = None):
        """
        Initialize cache manager with TTL configuration.

        Args:
            ttls: Optional dict mapping query types to TTL values in seconds.
        """
        self.ttls = ttls or DEFAULT_TTLS.copy()

    def _get_cache_key(self, user_id: str, query_type: str, patient_id: str | None = None) -> str:
        """Generate cache key for data."""
        pid = patient_id or "primary"
        return CACHE_KEY_TEMPLATE.format(user_id=user_id, query_type=query_type, patient_id=pid)

    def _get_metadata_key(self, user_id: str, query_type: str, patient_id: str | None = None) -> str:
        """Generate cache key for metadata."""
        pid = patient_id or "primary"
        return CACHE_METADATA_KEY_TEMPLATE.format(user_id=user_id, query_type=query_type, patient_id=pid)

    def get_ttl(self, query_type: str) -> int:
        """Get TTL for a specific query type."""
        return self.ttls.get(query_type, self.ttls["default"])

    def set_ttl(self, query_type: str, ttl_seconds: int):
        """Set custom TTL for a query type."""
        self.ttls[query_type] = ttl_seconds

    def get(self, user_id: str, query_type: str, patient_id: str | None = None) -> dict[str, Any] | None:
        """
        Retrieve cached data for a user and query type.

        Args:
            user_id: The user's unique identifier.
            query_type: Type of data (records, medications, etc.).
            patient_id: Optional patient identifier.
        """
        cache_key = self._get_cache_key(user_id, query_type, patient_id)
        metadata_key = self._get_metadata_key(user_id, query_type, patient_id)

        try:
            # Check if cache entry exists and is valid
            cached_data = cache.get(cache_key)
            metadata = cache.get(metadata_key)

            if cached_data is None or metadata is None:
                logger.debug("Cache miss for user %s, query %s", user_id, query_type)
                return None

            # Validate cached data structure
            if not self._validate_data(cached_data, metadata):
                logger.warning("Cache validation failed for user %s, query %s, patient %s", 
                               user_id, query_type, patient_id)
                self.delete(user_id, query_type, patient_id)
                return None

            logger.debug("Cache hit for user %s, query %s", user_id, query_type)

            # Return cached data with metadata
            return {
                "data": cached_data,
                "cached_at": metadata.get("cached_at"),
                "ttl": metadata.get("ttl"),
                "query_type": query_type,
            }

        except Exception as e:
            logger.error("Error retrieving from cache: %s", e)
            return None

    def set(
        self,
        user_id: str,
        query_type: str,
        data: dict[str, Any],
        ttl: int | None = None
    ) -> bool:
        """
        Cache data for a user and query type.

        Args:
            user_id: The user's unique identifier.
            query_type: Type of data being cached.
            data: The data to cache.
            ttl: Optional custom TTL in seconds.

        Returns:
            bool: True if data was cached successfully.
        """
        cache_key = self._get_cache_key(user_id, query_type)
        metadata_key = self._get_metadata_key(user_id, query_type)

        try:
            ttl_seconds = ttl or self.get_ttl(query_type)

            # Store data and metadata with same TTL
            metadata = {
                "user_id": user_id,
                "query_type": query_type,
                "patient_id": patient_id,
                "cached_at": timezone.now().isoformat(),
                "ttl": ttl_seconds,
                "data_hash": hash(str(data)),  # Simple integrity check
            }

            cache.set(cache_key, data, timeout=ttl_seconds)
            cache.set(metadata_key, metadata, timeout=ttl_seconds)

            logger.debug(
                "Cached data for user %s, query %s with TTL %s",
                user_id, query_type, ttl_seconds
            )
            return True

        except Exception as e:
            logger.error("Error caching data: %s", e)
            return False

    def delete(self, user_id: str, query_type: str, patient_id: str | None = None) -> bool:
        """
        Delete cached data for a user and query type.

        Args:
            user_id: The user's unique identifier.
            query_type: Type of data to delete.
            patient_id: Optional patient identifier.

        Returns:
            bool: True if deletion was successful.
        """
        cache_key = self._get_cache_key(user_id, query_type, patient_id)
        metadata_key = self._get_metadata_key(user_id, query_type, patient_id)

        try:
            cache.delete(cache_key)
            cache.delete(metadata_key)
            logger.debug("Deleted cache for user %s, query %s", user_id, query_type)
            return True
        except Exception as e:
            logger.error("Error deleting cache: %s", e)
            return False

    def clear_user_cache(self, user_id: str) -> bool:
        """
        Clear all cached data for a user.

        Args:
            user_id: The user's unique identifier.

        Returns:
            bool: True if operation was successful.
        """
        try:
            # Delete all known query types for this user
            for query_type in self.ttls.keys():
                if query_type != "default":
                    self.delete(user_id, query_type)

            logger.debug("Cleared all cache for user %s", user_id)
            return True
        except Exception as e:
            logger.error("Error clearing user cache: %s", e)
            return False

    def _validate_data(self, data: Any, metadata: dict) -> bool:
        """
        Validate cached data integrity.

        Args:
            data: The cached data.
            metadata: The cache metadata.

        Returns:
            bool: True if data is valid.
        """
        if not isinstance(data, (dict, list)):
            return False

        # Check data hash for integrity (if available)
        stored_hash = metadata.get("data_hash")
        if stored_hash:
            current_hash = hash(str(data))
            if current_hash != stored_hash:
                return False

        return True

    def is_cached(self, user_id: str, query_type: str) -> bool:
        """Check if data is cached and valid."""
        return self.get(user_id, query_type) is not None

    def get_cache_info(self, user_id: str, query_type: str) -> dict[str, Any] | None:
        """Get information about a cached entry without retrieving data."""
        metadata_key = self._get_metadata_key(user_id, query_type)
        metadata = cache.get(metadata_key)

        if metadata:
            ttl_remaining = cache.ttl(metadata_key) if hasattr(cache, 'ttl') else None
            return {
                "cached_at": metadata.get("cached_at"),
                "ttl": metadata.get("ttl"),
                "ttl_remaining": ttl_remaining,
            }
        return None


# Singleton instance
cache_manager = CacheManager()
