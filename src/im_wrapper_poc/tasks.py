"""
Celery tasks for IM Wrapper Plugin.

Handles async data fetching from Care APIs using the service account token.
Fetches patient records, medications, and encounters via existing Care APIs.

Features:
- Async data fetching to avoid blocking webhook responses
- Live data fetching (caching disabled for POC)
- PII sanitization 
- Audit logging
"""

import logging
from typing import Any

import requests
from celery import shared_task

from im_wrapper_poc.sanitizer import sanitizer
from im_wrapper_poc.audit import audit_logger

logger = logging.getLogger(__name__)

# API endpoints (relative to base URL)
# API endpoints are reconstructed dynamically in fetch_data_task based on the patient ID
API_ENDPOINTS = {
    "records": "patient/",
    "medications": "medication/request/",
    "encounters": "encounter/",
}


def get_service_account_headers() -> dict[str, str]:
    """
    Get authentication headers for service account API calls.

    Returns:
        dict: Headers with Authorization token.
    """
    from plug_config import manager

    # Get service account token from plugin config
    config = manager.get_config().get("im_wrapper_poc", {})
    token = config.get("IM_WRAPPER_SERVICE_ACCOUNT_TOKEN", "")

    return {
        "Authorization": f"Token {token}",
        "Content-Type": "application/json",
    }


def get_care_base_url() -> str:
    """Get Care API base URL from settings or config."""
    from plug_config import manager

    config = manager.get_config().get("im_wrapper_poc", {})
    return config.get("IM_WRAPPER_BASE_URL", "http://localhost:8000")


@shared_task(bind=True, max_retries=3, default_retry_delay=5)
def fetch_data_task(
    self,
    user_id: str,
    query_type: str,
    patient_id: str | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Fetch data from Care APIs asynchronously.

    Args:
        user_id: The ID of the user making the request.
        query_type: Type of data to fetch (records, medications, encounters).
        patient_id: Optional patient ID filter.
        params: Additional query parameters for the API.

    Returns:
        dict: Fetched data with metadata.
    """
    try:
        # Caching disabled for POC as requested to ensure fresh data
        # Data is now always fetched directly from the API.

        endpoint = API_ENDPOINTS.get(query_type)
        if not endpoint:
            error_msg = f"Unknown query type: {query_type}"
            logger.error(error_msg)
            return {"success": False, "error": error_msg}

        # Prepare request
        base_url = get_care_base_url().rstrip("/")
        request_params = params or {}

        # Format the endpoint URLs correctly based on query_type routing in Care
        if query_type == "records" and patient_id:
            url = f"{base_url}/api/v1/patient/{patient_id}/"
        elif query_type == "medications" and patient_id:
            # These are nested under patient_nested_router
            url = f"{base_url}/api/v1/patient/{patient_id}/{endpoint}"
        else:
            # These are top-level routers (encounters)
            url = f"{base_url}/api/v1/{endpoint}"
            if patient_id:
                request_params["patient"] = patient_id

        headers = get_service_account_headers()

        # Make API request
        logger.debug("Fetching %s for user %s from %s", query_type, user_id, url)
        response = requests.get(
            url,
            headers=headers,
            params=request_params,
            timeout=30,
        )
        response.raise_for_status()

        data = response.json()

        # Handle paginated responses
        if isinstance(data, dict) and "results" in data:
            data = data.get("results", [])
        
        raw_count = len(data) if isinstance(data, list) else 1
        logger.info("Fetched %d raw items for %s", raw_count, query_type)

        # PII Sanitization before caching
        sanitized_data = sanitizer.sanitize(
            data,
            query_type,
            user_id,
        )
        
        sanitized_count = len(sanitized_data) if isinstance(sanitized_data, list) else 1
        logger.info("Sanitized %d items for %s", sanitized_count, query_type)

        # Validate no cross-patient data (if patient_id provided)
        if patient_id and isinstance(sanitized_data, (dict, list)):
            if not sanitizer.validate_no_cross_patient_data(sanitized_data, patient_id):
                error_msg = "Cross-patient data detected - rejecting response"
                logger.error(error_msg)
                audit_logger.log_error(
                    error_type="PII_VALIDATION_FAILURE",
                    error_message=error_msg,
                    user_id=user_id,
                )
                return {"success": False, "error": "Data validation failed"}

        # Log sanitization
        stats = sanitizer.get_sanitization_stats()
        audit_logger.log_pii_sanitization(
            user_id=user_id,
            data_type=query_type,
            fields_removed=stats.get("fields_sanitized", 0),
            validation_passed=True,
        )
        sanitizer.reset_stats()

        # Caching disabled for POC

        # Audit log the fetch
        data_count = len(sanitized_data) if isinstance(sanitized_data, list) else 1
        audit_logger.log_data_fetch(
            user_id=user_id,
            query_type=query_type,
            patient_id=patient_id,
            data_count=data_count,
            cached=False,
            api_endpoint=endpoint,
        )

        return {
            "success": True,
            "data": sanitized_data,
            "source": "api",
        }

    except requests.exceptions.Timeout:
        error_msg = f"Timeout fetching {query_type} for user {user_id}"
        logger.error(error_msg)
        audit_logger.log_error(
            error_type="API_TIMEOUT",
            error_message=error_msg,
            user_id=user_id,
        )
        # Retry on timeout
        raise self.retry(exc=Exception(error_msg))

    except requests.exceptions.RequestException as e:
        error_msg = f"Request failed for {query_type}: {str(e)}"
        logger.error(error_msg)
        audit_logger.log_error(
            error_type="API_REQUEST_FAILED",
            error_message=error_msg,
            user_id=user_id,
        )
        return {"success": False, "error": error_msg}

    except Exception as e:
        error_msg = f"Unexpected error fetching {query_type}: {str(e)}"
        logger.error(error_msg, exc_info=True)
        audit_logger.log_error(
            error_type="UNEXPECTED_ERROR",
            error_message=error_msg,
            user_id=user_id,
        )
        return {"success": False, "error": error_msg}


@shared_task
def clear_user_cache_task(user_id: str) -> bool:
    """Clear all cached data for a user."""
    try:
        success = cache_manager.clear_user_cache(user_id)
        logger.debug("Cleared cache for user %s: %s", user_id, success)
        return success
    except Exception as e:
        logger.error("Error clearing cache for user %s: %s", user_id, e)
        return False


@shared_task
def log_session_ended_task(user_id: str, phone_number: str, reason: str = "timeout"):
    """Log session end and cleanup."""
    audit_logger.log_session_ended(user_id, phone_number, reason)
    clear_user_cache_task.delay(user_id)
