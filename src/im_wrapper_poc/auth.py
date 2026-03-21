"""
Authentication module for IM Wrapper Plugin.

Handles phone number-based authentication with optional DOB verification.
Implements rate limiting with 3 attempts per session before blocking.
Works for both patients and staff users.
"""

import logging
from datetime import datetime, timedelta
from typing import Any, Optional

from django.core.cache import cache
from django.db.models import Q

from care.emr.models.patient import Patient, PatientIdentifier, PatientUser
from care.users.models import User

logger = logging.getLogger(__name__)

# Cache key templates
AUTH_ATTEMPT_KEY_TEMPLATE = "im_wrapper:auth_attempts:{phone_number}"
AUTH_LOCKOUT_KEY_TEMPLATE = "im_wrapper:auth_lockout:{phone_number}"
AUTH_SESSION_KEY_TEMPLATE = "im_wrapper:auth_session:{phone_number}"

# Default configuration (can be overridden via plugin_config.py)
MAX_AUTH_ATTEMPTS = 3
AUTH_LOCKOUT_DURATION_MINUTES = 15


class AuthenticationError(Exception):
    """Base exception for authentication errors."""
    pass


class PhoneNotFoundError(AuthenticationError):
    """Raised when phone number is not found in the system."""
    pass


class AccountLockedError(AuthenticationError):
    """Raised when account is locked due to too many failed attempts."""
    pass


class InvalidCredentialsError(AuthenticationError):
    """Raised when DOB verification fails."""
    pass


class AuthManager:
    """
    Manages authentication for IM Wrapper.

    Handles phone number lookup, DOB verification, rate limiting,
    and session management for both patients and staff.
    """

    def __init__(self, max_attempts: int = None, lockout_duration: int = None):
        self.max_attempts = max_attempts or MAX_AUTH_ATTEMPTS
        self.lockout_duration = lockout_duration or AUTH_LOCKOUT_DURATION_MINUTES

    def _get_attempts_key(self, phone_number: str) -> str:
        """Generate cache key for auth attempts."""
        return AUTH_ATTEMPT_KEY_TEMPLATE.format(phone_number=phone_number)

    def _get_lockout_key(self, phone_number: str) -> str:
        """Generate cache key for lockout status."""
        return AUTH_LOCKOUT_KEY_TEMPLATE.format(phone_number=phone_number)

    def _get_session_key(self, phone_number: str) -> str:
        """Generate cache key for authenticated session."""
        return AUTH_SESSION_KEY_TEMPLATE.format(phone_number=phone_number)

    def is_locked_out(self, phone_number: str) -> bool:
        """Check if the phone number is currently locked out."""
        lockout_key = self._get_lockout_key(phone_number)
        return cache.get(lockout_key) is not None

    def get_remaining_attempts(self, phone_number: str) -> int:
        """Get remaining authentication attempts for a phone number."""
        attempts_key = self._get_attempts_key(phone_number)
        attempts = cache.get(attempts_key, 0)
        return max(0, self.max_attempts - attempts)

    def increment_attempts(self, phone_number: str) -> int:
        """Increment failed auth attempts and return current count."""
        attempts_key = self._get_attempts_key(phone_number)
        attempts = cache.get(attempts_key, 0) + 1

        # Store with expiry matching lockout duration
        cache.set(
            attempts_key,
            attempts,
            timeout=self.lockout_duration * 60
        )

        # If max attempts reached, lock out the account
        if attempts >= self.max_attempts:
            self._lockout_account(phone_number)
            logger.warning(
                "Account locked for phone %s after %d failed attempts",
                phone_number, attempts
            )

        return attempts

    def _lockout_account(self, phone_number: str):
        """Lock out an account for the specified duration."""
        lockout_key = self._get_lockout_key(phone_number)
        cache.set(
            lockout_key,
            True,
            timeout=self.lockout_duration * 60
        )

    def reset_attempts(self, phone_number: str):
        """Reset failed auth attempts (on successful authentication)."""
        attempts_key = self._get_attempts_key(phone_number)
        cache.delete(attempts_key)

    def _get_facility_id_for_patient(self, patient) -> str | None:
        """Resolve the facility ID for a patient via their most recent identifier."""
        identifier = PatientIdentifier.objects.filter(
            patient=patient, facility__isnull=False
        ).select_related("facility").first()
        return str(identifier.facility.external_id) if identifier else None

    def lookup_by_phone(self, phone_number: str) -> dict[str, Any] | None:
        """
        Look up a user or patient by phone number.

        Args:
            phone_number: The phone number to look up.

        Returns:
            dict | None: User/patient info if found, None otherwise.
        """
        # Normalize phone number (remove spaces, ensure + prefix)
        normalized_phone = self._normalize_phone(phone_number)

        # First, check for staff users
        try:
            user = User.objects.get(
                Q(phone_number=normalized_phone) | Q(alt_phone_number=normalized_phone),
                deleted=False
            )
            return {
                "type": "staff",
                "user_id": str(user.external_id),
                "username": user.username,
                "date_of_birth": user.date_of_birth,
                "phone_number": user.phone_number,
                "alt_phone_number": user.alt_phone_number,
            }
        except User.DoesNotExist:
            pass

        # Check for patients
        try:
            patient = Patient.objects.get(
                phone_number=normalized_phone,
                deleted=False
            )
            facility_id = self._get_facility_id_for_patient(patient)
            return {
                "type": "patient",
                "user_id": str(patient.external_id),
                "facility_id": facility_id,
                "name": patient.name,
                "date_of_birth": patient.date_of_birth,
                "phone_number": patient.phone_number,
            }
        except Patient.DoesNotExist:
            pass

        # Check for patient users (linked users who can access patient records)
        try:
            patient_user = PatientUser.objects.select_related("user", "patient").get(
                user__phone_number=normalized_phone,
                user__deleted=False,
                patient__deleted=False
            )
            facility_id = self._get_facility_id_for_patient(patient_user.patient)
            return {
                "type": "patient_user",
                "user_id": str(patient_user.user.external_id),
                "patient_id": str(patient_user.patient.external_id),
                "facility_id": facility_id,
                "name": patient_user.patient.name,
                "date_of_birth": patient_user.patient.date_of_birth,
                "phone_number": patient_user.user.phone_number,
            }
        except PatientUser.DoesNotExist:
            pass

        return None

    def _normalize_phone(self, phone_number: str) -> str:
        """Normalize phone number to E.164 format."""
        cleaned = "".join(c for c in phone_number if c.isdigit() or c == "+")
        if not cleaned.startswith("+"):
            cleaned = "+" + cleaned
        return cleaned

    def verify_dob(self, user_info: dict, provided_dob: str) -> bool:
        """
        Verify date of birth against stored value.

        Args:
            user_info: The user/patient info dict.
            provided_dob: The DOB provided by user (DD/MM/YYYY or YYYY-MM-DD).

        Returns:
            bool: True if DOB matches, False otherwise.
        """
        stored_dob = user_info.get("date_of_birth")
        if not stored_dob:
            # No DOB stored, skip verification
            return True

        try:
            # Parse provided DOB
            parsed_dob = self._parse_dob(provided_dob)
            if not parsed_dob:
                return False

            return stored_dob == parsed_dob
        except (ValueError, TypeError):
            return False

    def _parse_dob(self, dob_str: str) -> Optional[datetime.date]:
        """Parse date of birth from various formats."""
        formats = ["%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y"]

        for fmt in formats:
            try:
                return datetime.strptime(dob_str.strip(), fmt).date()
            except ValueError:
                continue

        return None

    def _locked_out_response(self) -> dict[str, Any]:
        """Return a standard locked-out response dict."""
        return {
            "success": False,
            "user_id": None,
            "user_type": None,
            "user_info": None,
            "message": (
                f"Too many failed attempts. Please try again after "
                f"{self.lockout_duration} minutes."
            ),
            "requires_dob": False,
            "attempts_remaining": 0,
            "locked_out": True,
        }

    def authenticate(self, phone_number: str, date_of_birth: Optional[str] = None) -> dict[str, Any]:
        """
        Authenticate a user by phone number and optional DOB.

        Args:
            phone_number: The user's phone number.
            date_of_birth: Optional date of birth for verification.

        Returns:
            dict: Authentication result with keys:
                - success: bool
                - user_id: str | None
                - user_type: str | None
                - user_info: dict | None
                - message: str
                - requires_dob: bool
                - attempts_remaining: int
        """
        normalized_phone = self._normalize_phone(phone_number)

        # Check if locked out
        if self.is_locked_out(normalized_phone):
            return self._locked_out_response()

        # Look up user by phone
        user_info = self.lookup_by_phone(normalized_phone)

        if not user_info:
            # Phone not found - reject immediately, no retries
            logger.warning("Authentication failed: Phone number not found: %s", normalized_phone)
            return {
                "success": False,
                "user_id": None,
                "user_type": None,
                "user_info": None,
                "message": "Phone number not registered in the system. Please contact support.",
                "requires_dob": False,
                "attempts_remaining": 0,
                "phone_not_found": True,
            }

        # Check if DOB verification is required
        stored_dob = user_info.get("date_of_birth")
        requires_dob = stored_dob is not None

        if requires_dob and not date_of_birth:
            return {
                "success": False,
                "user_id": None,
                "user_type": None,
                "user_info": user_info,
                "message": "Please provide your date of birth (DD/MM/YYYY) for verification.",
                "requires_dob": True,
                "attempts_remaining": self.get_remaining_attempts(normalized_phone),
                "phone_not_found": False,
            }

        if requires_dob and date_of_birth:
            if not self.verify_dob(user_info, date_of_birth):
                # DOB verification failed
                attempts = self.increment_attempts(normalized_phone)
                remaining = max(0, self.max_attempts - attempts)

                if self.is_locked_out(normalized_phone):
                    return self._locked_out_response()

                return {
                    "success": False,
                    "user_id": None,
                    "user_type": None,
                    "user_info": None,
                    "message": f"Date of birth does not match. {remaining} attempts remaining.",
                    "requires_dob": True,
                    "attempts_remaining": remaining,
                    "phone_not_found": False,
                }

        # Authentication successful
        self.reset_attempts(normalized_phone)
        self._create_session(normalized_phone, user_info)

        user_type = user_info.get("type", "unknown")
        name = user_info.get("name", user_info.get("username", "User"))

        return {
            "success": True,
            "user_id": user_info.get("user_id"),
            "user_type": user_type,
            "user_info": user_info,
            "message": f"Welcome, {name}! You are now authenticated.",
            "requires_dob": False,
            "attempts_remaining": self.max_attempts,
            "phone_not_found": False,
        }

    def _create_session(self, phone_number: str, user_info: dict):
        """Create an authenticated session in cache."""
        session_key = self._get_session_key(phone_number)
        session_data = {
            "user_id": user_info.get("user_id"),
            "patient_id": user_info.get("patient_id"),
            "user_type": user_info.get("type"),
            "authenticated_at": datetime.now().isoformat(),
            "phone_number": phone_number,
        }
        # Session valid for 2 hours
        cache.set(session_key, session_data, timeout=7200)

    def is_authenticated(self, phone_number: str) -> bool:
        """Check if a phone number has an active authenticated session."""
        normalized_phone = self._normalize_phone(phone_number)
        session_key = self._get_session_key(normalized_phone)
        return cache.get(session_key) is not None

    def get_session(self, phone_number: str) -> Optional[dict]:
        """Get session data for an authenticated user."""
        normalized_phone = self._normalize_phone(phone_number)
        session_key = self._get_session_key(normalized_phone)
        return cache.get(session_key)

    def logout(self, phone_number: str):
        """End an authenticated session."""
        normalized_phone = self._normalize_phone(phone_number)
        session_key = self._get_session_key(normalized_phone)
        cache.delete(session_key)
        self.reset_attempts(normalized_phone)


# Singleton instance
auth_manager = AuthManager()
