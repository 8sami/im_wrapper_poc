"""
PII Sanitization module for IM Wrapper Plugin.

Strips all fields that could identify other patients before responding.
Returns only minimum necessary fields. Sanitizes at the response layer
before anything is sent to WhatsApp.
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)

# Fields that should NEVER be exposed in WhatsApp responses (for DPDP compliance)
PII_SENSITIVE_FIELDS = {
    # Identifiers of OTHER patients
    "external_id",
    "id",
    "pk",
    "created_by_id",
    "updated_by_id",
    "patient_id",  # When referring to other patients
    "user_id",     # When referring to other users
    "auth_token",
    "password",
    "totp_secret",
    "pf_p256dh",
    "pf_auth",
    "pf_endpoint",
}

# Fields allowed for each data type
ALLOWED_FIELDS = {
    "patient_records": {
        "name",
        "gender",
        "age",
        "blood_group",
        "phone_number",
        "emergency_phone_number",
        "address",
        "pincode",
        "date_of_birth",
        "year_of_birth",
    },
    "medications": {
        "medication",
        "dosage",
        "frequency",
        "duration",
        "prescribed_by",
        "prescribed_date",
        "status",
        "notes",
    },
    "procedures": {
        "procedure_name",
        "procedure_code",
        "performed_date",
        "performed_by",
        "facility",
        "status",
        "outcome",
        "notes",
    },
    "encounters": {
        "encounter_type",
        "period_start",
        "period_end",
        "status",
        "facility",
        "diagnosis",
    },
    "observations": {
        "observation_type",
        "value",
        "unit",
        "effective_date",
        "status",
    },
}


class PIISanitizer:
    """
    Sanitizes PII from data before sending to external IM platforms.

    Implements DPDP compliance by:
    - Stripping fields that identify OTHER patients
    - Returning only minimum necessary fields
    - Sanitizing at the response layer
    - Logging sanitization actions for audit
    """

    def __init__(self):
        self.sanitization_count = 0

    def sanitize(
        self,
        data: dict[str, Any] | list[dict],
        data_type: str,
        requesting_user_id: str
    ) -> dict[str, Any] | list[dict]:
        """
        Sanitize data by removing PII and limiting to allowed fields.

        Args:
            data: The raw data to sanitize (dict or list of dicts).
            data_type: Type of data ('records', 'medications', 'procedures', etc.).
            requesting_user_id: The ID of the user making the request.

        Returns:
            dict | list: Sanitized data with PII removed.
        """
        if isinstance(data, list):
            return [self._sanitize_item(item, data_type, requesting_user_id) for item in data]

        return self._sanitize_item(data, data_type, requesting_user_id)

    def _sanitize_item(
        self,
        item: dict[str, Any],
        data_type: str,
        requesting_user_id: str
    ) -> dict[str, Any]:
        """Sanitize a single data item."""
        if not isinstance(item, dict):
            return item

        allowed = ALLOWED_FIELDS.get(data_type, set())
        sanitized = {}

        for key, value in item.items():
            # Skip sensitive PII fields
            if key in PII_SENSITIVE_FIELDS:
                self.sanitization_count += 1
                logger.debug("Sanitized field %s for user %s", key, requesting_user_id)
                continue

            # Only include allowed fields for the data type
            if allowed and key not in allowed:
                continue

            # Recursively sanitize nested dicts
            if isinstance(value, dict):
                sanitized[key] = self._sanitize_nested(value, requesting_user_id)
            elif isinstance(value, list):
                sanitized[key] = self._sanitize_list(value, requesting_user_id)
            else:
                sanitized[key] = value

        return sanitized

    def _sanitize_nested(self, data: dict, requesting_user_id: str) -> dict:
        """Recursively sanitize nested dictionaries."""
        result = {}
        for key, value in data.items():
            if key in PII_SENSITIVE_FIELDS:
                continue
            if isinstance(value, dict):
                result[key] = self._sanitize_nested(value, requesting_user_id)
            elif isinstance(value, list):
                result[key] = self._sanitize_list(value, requesting_user_id)
            else:
                result[key] = value
        return result

    def _sanitize_list(self, data: list, requesting_user_id: str) -> list:
        """Recursively sanitize lists."""
        result = []
        for item in data:
            if isinstance(item, dict):
                result.append(self._sanitize_nested(item, requesting_user_id))
            elif isinstance(item, list):
                result.append(self._sanitize_list(item, requesting_user_id))
            else:
                result.append(item)
        return result

    def sanitize_patient_records(
        self,
        records: dict[str, Any] | list[dict],
        requesting_user_id: str
    ) -> dict[str, Any] | list[dict]:
        """Sanitize patient records data."""
        return self.sanitize(records, "patient_records", requesting_user_id)

    def sanitize_medications(
        self,
        medications: list[dict],
        requesting_user_id: str
    ) -> list[dict]:
        """Sanitize medications data."""
        return self.sanitize(medications, "medications", requesting_user_id)

    def sanitize_procedures(
        self,
        procedures: list[dict],
        requesting_user_id: str
    ) -> list[dict]:
        """Sanitize procedures data."""
        return self.sanitize(procedures, "procedures", requesting_user_id)

    def sanitize_encounters(
        self,
        encounters: list[dict],
        requesting_user_id: str
    ) -> list[dict]:
        """Sanitize encounters data."""
        return self.sanitize(encounters, "encounters", requesting_user_id)

    def sanitize_observations(
        self,
        observations: list[dict],
        requesting_user_id: str
    ) -> list[dict]:
        """Sanitize observations/lab results data."""
        return self.sanitize(observations, "observations", requesting_user_id)

    def validate_no_cross_patient_data(
        self,
        data: dict[str, Any] | list[dict],
        requesting_patient_id: str
    ) -> bool:
        """
        Validate that data does not contain information about other patients.

        Args:
            data: The data to validate.
            requesting_patient_id: The ID of the patient making the request.

        Returns:
            bool: True if data is valid, False if cross-patient data detected.
        """
        if isinstance(data, list):
            return all(
                self._validate_item_no_cross_patient(item, requesting_patient_id)
                for item in data
            )
        return self._validate_item_no_cross_patient(data, requesting_patient_id)

    def _validate_item_no_cross_patient(
        self,
        item: dict[str, Any],
        requesting_patient_id: str
    ) -> bool:
        """Validate a single item doesn't contain other patient data."""
        if not isinstance(item, dict):
            return True

        # Check for patient_id field
        item_patient_id = item.get("patient_id") or item.get("patient", {}).get("id")

        if item_patient_id and str(item_patient_id) != str(requesting_patient_id):
            logger.error(
                "Cross-patient data detected! Requesting: %s, Found: %s",
                requesting_patient_id, item_patient_id
            )
            return False

        return True

    def get_sanitization_stats(self) -> dict[str, int]:
        """Get sanitization statistics."""
        return {
            "fields_sanitized": self.sanitization_count,
        }

    def reset_stats(self):
        """Reset sanitization statistics."""
        self.sanitization_count = 0


# Singleton instance
sanitizer = PIISanitizer()
