"""
Audit Logging module for IM Wrapper Plugin.

Wraps Care's existing audit_log infrastructure to log IM wrapper operations.
Logs: who requested, what was fetched, timestamp for DPDP compliance.

Reuses: care.audit_log.middleware, care.audit_log.receivers, care.audit_log.helpers
"""

import json
import logging
from datetime import datetime
from typing import Any

from django.conf import settings

# Import Care's audit infrastructure
from care.audit_log.middleware import AuditLogMiddleware
from care.audit_log.helpers import LogJsonEncoder

logger = logging.getLogger(__name__)

# IM Wrapper specific audit log prefix
AUDIT_LOG_PREFIX = "IM_WRAPPER_AUDIT"


class IMAuditLogger:
    """
    Audit logger for IM Wrapper operations.

    Wraps Care's existing audit infrastructure to provide DPDP-compliant
    logging of all IM wrapper data access and operations.

    Logs:
    - Authentication attempts (success/failure)
    - Data fetch operations (what was fetched, by whom)
    - Message sent/received
    - PII sanitization actions
    - Rate limiting/blocking events
    """

    def __init__(self):
        self.enabled = getattr(settings, "AUDIT_LOG_ENABLED", True)

    def _log(
        self,
        action: str,
        actor: str | None,
        entity_type: str,
        entity_id: str | None,
        details: dict[str, Any],
        request_id: str | None = None
    ):
        """
        Internal method to create audit log entry.

        Args:
            action: The action being performed (e.g., 'data_fetch', 'auth_attempt').
            actor: The identifier of the user performing the action.
            entity_type: Type of entity affected (e.g., 'patient', 'medication').
            entity_id: ID of the entity affected.
            details: Additional details about the action.
            request_id: Optional request ID for tracing.
        """
        if not self.enabled:
            return

        try:
            # Get request context from middleware if available
            if not request_id and AuditLogMiddleware.is_request():
                request_id = AuditLogMiddleware.get_current_request_id()

            # Format the audit log entry
            timestamp = datetime.now().isoformat()
            log_entry = {
                "timestamp": timestamp,
                "action": action,
                "actor": actor or "anonymous",
                "entity_type": entity_type,
                "entity_id": entity_id,
                "details": details,
                "request_id": request_id,
                "source": "im_wrapper",
            }

            # Log using Care's existing audit infrastructure
            # Format matches Care's AUDIT_LOG format
            logger.info(
                "%s::%s|%s|%s|%s|ID:%s|%s",
                AUDIT_LOG_PREFIX,
                request_id or "no-request-id",
                actor or "anonymous",
                action,
                entity_type,
                entity_id or "N/A",
                json.dumps(details, cls=LogJsonEncoder),
            )

        except Exception as e:
            # Don't let audit logging failures break functionality
            logger.error("Failed to create audit log entry: %s", e)

    def log_authentication_attempt(
        self,
        phone_number: str,
        success: bool,
        user_id: str | None = None,
        user_type: str | None = None,
        failure_reason: str | None = None,
        attempts_remaining: int | None = None,
    ):
        """Log an authentication attempt."""
        self._log(
            action="AUTH_ATTEMPT",
            actor=user_id,
            entity_type="user",
            entity_id=user_id,
            details={
                "phone_number": self._mask_phone(phone_number),
                "success": success,
                "user_type": user_type,
                "failure_reason": failure_reason,
                "attempts_remaining": attempts_remaining,
            },
        )

    def log_authentication_success(
        self,
        phone_number: str,
        user_id: str,
        user_type: str,
        auth_method: str = "phone_dob",
    ):
        """Log successful authentication."""
        self._log(
            action="AUTH_SUCCESS",
            actor=user_id,
            entity_type="user",
            entity_id=user_id,
            details={
                "phone_number": self._mask_phone(phone_number),
                "user_type": user_type,
                "auth_method": auth_method,
            },
        )

    def log_authentication_failure(
        self,
        phone_number: str,
        reason: str,
        attempts_remaining: int | None = None,
    ):
        """Log failed authentication."""
        self._log(
            action="AUTH_FAILURE",
            actor=None,
            entity_type="user",
            entity_id=None,
            details={
                "phone_number": self._mask_phone(phone_number),
                "reason": reason,
                "attempts_remaining": attempts_remaining,
            },
        )

    def log_account_locked(
        self,
        phone_number: str,
        lockout_duration: int,
        failed_attempts: int,
    ):
        """Log account lockout due to failed attempts."""
        self._log(
            action="ACCOUNT_LOCKED",
            actor=None,
            entity_type="user",
            entity_id=None,
            details={
                "phone_number": self._mask_phone(phone_number),
                "lockout_duration_minutes": lockout_duration,
                "failed_attempts": failed_attempts,
            },
        )

    def log_data_fetch(
        self,
        user_id: str,
        query_type: str,
        patient_id: str | None,
        data_count: int,
        cached: bool = False,
        api_endpoint: str | None = None,
    ):
        """Log a data fetch operation."""
        self._log(
            action="DATA_FETCH",
            actor=user_id,
            entity_type=query_type,
            entity_id=patient_id,
            details={
                "query_type": query_type,
                "patient_id": patient_id,
                "data_count": data_count,
                "cached": cached,
                "api_endpoint": api_endpoint,
            },
        )

    def log_message_sent(
        self,
        user_id: str,
        phone_number: str,
        message_type: str,
        message_size: int,
        success: bool,
        error: str | None = None,
    ):
        """Log a message sent to a user."""
        self._log(
            action="MESSAGE_SENT",
            actor=user_id,
            entity_type="message",
            entity_id=None,
            details={
                "recipient_phone": self._mask_phone(phone_number),
                "message_type": message_type,
                "message_size_bytes": message_size,
                "success": success,
                "error": error,
            },
        )

    def log_message_received(
        self,
        phone_number: str,
        message_type: str,
        command: str | None = None,
    ):
        """Log a message received from a user."""
        self._log(
            action="MESSAGE_RECEIVED",
            actor=None,
            entity_type="message",
            entity_id=None,
            details={
                "sender_phone": self._mask_phone(phone_number),
                "message_type": message_type,
                "command": command,
            },
        )

    def log_pii_sanitization(
        self,
        user_id: str,
        data_type: str,
        fields_removed: int,
        validation_passed: bool,
    ):
        """Log PII sanitization operation."""
        self._log(
            action="PII_SANITIZATION",
            actor=user_id,
            entity_type=data_type,
            entity_id=None,
            details={
                "data_type": data_type,
                "fields_removed": fields_removed,
                "validation_passed": validation_passed,
            },
        )

    def log_rate_limit_hit(
        self,
        phone_number: str,
        limit_type: str,
        current_count: int,
        limit: int,
    ):
        """Log rate limiting event."""
        self._log(
            action="RATE_LIMIT_HIT",
            actor=None,
            entity_type="rate_limit",
            entity_id=None,
            details={
                "phone_number": self._mask_phone(phone_number),
                "limit_type": limit_type,
                "current_count": current_count,
                "limit": limit,
            },
        )

    def log_session_created(
        self,
        user_id: str,
        phone_number: str,
        session_duration_minutes: int = 30,
    ):
        """Log session creation."""
        self._log(
            action="SESSION_CREATED",
            actor=user_id,
            entity_type="session",
            entity_id=None,
            details={
                "phone_number": self._mask_phone(phone_number),
                "session_duration_minutes": session_duration_minutes,
            },
        )

    def log_session_ended(
        self,
        user_id: str,
        phone_number: str,
        reason: str = "timeout",
    ):
        """Log session termination."""
        self._log(
            action="SESSION_ENDED",
            actor=user_id,
            entity_type="session",
            entity_id=None,
            details={
                "phone_number": self._mask_phone(phone_number),
                "reason": reason,
            },
        )

    def log_error(
        self,
        error_type: str,
        error_message: str,
        user_id: str | None = None,
        phone_number: str | None = None,
    ):
        """Log an error event."""
        self._log(
            action="ERROR",
            actor=user_id,
            entity_type="error",
            entity_id=None,
            details={
                "error_type": error_type,
                "error_message": error_message,
                "phone_number": self._mask_phone(phone_number) if phone_number else None,
            },
        )

    def _mask_phone(self, phone_number: str | None) -> str | None:
        """Mask phone number for privacy in logs."""
        if not phone_number:
            return None
        # Show only last 4 digits
        return "*" * (len(phone_number) - 4) + phone_number[-4:] if len(phone_number) > 4 else "****"


# Singleton instance
audit_logger = IMAuditLogger()
