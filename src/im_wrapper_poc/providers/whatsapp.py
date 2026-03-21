"""
WhatsAppProvider - WhatsApp Business API implementation for IM Wrapper.

Implements the BaseIMProvider interface for WhatsApp Business Platform.
Supports interactive menus (buttons/lists) and command-based fallback.
"""

import datetime
import json
import logging
from typing import Any

import requests

from im_wrapper_poc.base import BaseIMProvider
from im_wrapper_poc.auth import auth_manager
from im_wrapper_poc.tasks import fetch_data_task
from im_wrapper_poc.audit import audit_logger

logger = logging.getLogger(__name__)

# FHIR encounter class code → human-readable label mapping
ENCOUNTER_CLASS_MAP = {
    "imp": "Inpatient",
    "amb": "Ambulatory / Outpatient",
    "obsenc": "Observation",
    "emer": "Emergency",
    "vr": "Virtual",
    "hh": "Home Health",
}


def get_config() -> dict[str, Any]:
    """Get plugin configuration from plug_config."""
    from plug_config import manager
    return manager.get_config().get("im_wrapper_poc", {})


class WhatsAppProvider(BaseIMProvider):
    """
    WhatsApp Business API provider implementation.

    Supports:
    - Interactive messages (buttons, lists)
    - Text messages with command fallback
    - Webhook verification
    - Authentication via phone + DOB
    """

    provider_name = "whatsapp"

    def __init__(self):
        self.config = get_config()
        self.api_url = self.config.get("WHATSAPP_API_URL", "https://graph.facebook.com/v18.0")
        self.phone_number_id = self.config.get("WHATSAPP_PHONE_NUMBER_ID", "")
        self.access_token = self.config.get("WHATSAPP_ACCESS_TOKEN", "")
        self.webhook_verify_token = self.config.get("WHATSAPP_WEBHOOK_VERIFY_TOKEN", "")

    def _get_api_headers(self) -> dict[str, str]:
        """Get API request headers."""
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }

    def send_message(
        self,
        recipient_id: str,
        message: str | dict,
        message_type: str = "text"
    ) -> bool:
        """
        Send a message to a WhatsApp user.

        Args:
            recipient_id: The user's WhatsApp phone number.
            message: Message content (text or structured dict).
            message_type: Type of message ('text', 'interactive', 'template').

        Returns:
            bool: True if message sent successfully.
        """
        try:
            url = f"{self.api_url}/{self.phone_number_id}/messages"

            # Build message payload based on type
            if message_type == "text" and isinstance(message, str):
                payload = {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": recipient_id,
                    "type": "text",
                    "text": {"body": message},
                }
            elif message_type == "interactive" and isinstance(message, dict):
                payload = {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": recipient_id,
                    "type": "interactive",
                    "interactive": message,
                }
            elif message_type == "template" and isinstance(message, dict):
                payload = {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": recipient_id,
                    "type": "template",
                    "template": message,
                }
            else:
                logger.error("Invalid message format: type=%s, message=%s", message_type, message)
                return False

            response = requests.post(
                url,
                headers=self._get_api_headers(),
                json=payload,
                timeout=30,
            )
            response.raise_for_status()

            result = response.json()
            success = result.get("messages") is not None

            # Audit log the message
            audit_logger.log_message_sent(
                user_id="whatsapp_provider",
                phone_number=recipient_id,
                message_type=message_type,
                message_size=len(json.dumps(message)),
                success=success,
                error=None if success else result.get("error", {}).get("message"),
            )

            return success

        except requests.exceptions.RequestException as e:
            logger.error("Failed to send WhatsApp message: %s", e)
            audit_logger.log_message_sent(
                user_id="whatsapp_provider",
                phone_number=recipient_id,
                message_type=message_type,
                message_size=len(json.dumps(message)) if message else 0,
                success=False,
                error=str(e),
            )
            return False

    def receive_message(self, payload: dict) -> dict[str, Any]:
        """
        Process incoming WhatsApp webhook payload.

        Args:
            payload: The raw webhook payload from WhatsApp.

        Returns:
            dict: Normalized message data.
        """
        try:
            # Extract entry and changes
            entry = payload.get("entry", [{}])[0]
            changes = entry.get("changes", [{}])[0]
            value = changes.get("value", {})

            # Get message data
            messages = value.get("messages", [])
            if not messages:
                if "statuses" in value:
                    return {"valid": False, "message": "Delivery status update received (ignored)", "is_status": True}
                return {"valid": False, "message": "No messages in payload"}

            message = messages[0]
            sender = message.get("from")
            message_type = message.get("type")

            # Extract message content based on type
            content = ""
            if message_type == "text":
                content = message.get("text", {}).get("body", "")
            elif message_type == "interactive":
                interactive = message.get("interactive", {})
                if "button_reply" in interactive:
                    content = interactive["button_reply"].get("id", "")
                elif "list_reply" in interactive:
                    content = interactive["list_reply"].get("id", "")

            # Audit log received message
            audit_logger.log_message_received(
                phone_number=sender,
                message_type=message_type,
                command=self._extract_command(content),
            )

            return {
                "valid": True,
                "sender_id": sender,
                "message_text": content,
                "message_type": message_type,
                "timestamp": message.get("timestamp"),
                "metadata": {
                    "phone_number_id": value.get("metadata", {}).get("phone_number_id"),
                    "display_phone_number": value.get("metadata", {}).get("display_phone_number"),
                },
            }

        except Exception as e:
            logger.error("Error processing WhatsApp message: %s", e)
            return {"valid": False, "message": str(e)}

    def _extract_command(self, text: str) -> str | None:
        """Extract command from message text."""
        text = text.strip().lower()
        if text.startswith("/"):
            return text[1:].split()[0]
        return None

    def format_response(self, data: dict, response_type: str) -> str | dict:
        """
        Format data into a WhatsApp-friendly response.

        Args:
            data: The raw data to format.
            response_type: Type of response ('records', 'medications', 'encounters', etc.).

        Returns:
            str | dict: Formatted message (text or interactive).
        """
        formatters = {
            "records": self._format_records,
            "medications": self._format_medications,
            "encounters": self._format_encounters,
            "menu": self._format_main_menu,
            "auth_prompt": self._format_auth_prompt,
            "help": self._format_help,
        }

        formatter = formatters.get(response_type, self._format_generic)
        return formatter(data)

    def _format_records(self, data: dict | list) -> str:
        """Format patient records."""
        if isinstance(data, list):
            data = data[0] if data else {}

        if not data:
            return "No records found."

        lines = ["*Your Health Records*", ""]
        lines.append(f"*Name:* {data.get('name') or 'N/A'}")
        lines.append(f"*Gender:* {str(data.get('gender') or 'N/A').capitalize()}")
        lines.append(f"*Blood Group:* {str(data.get('blood_group') or 'N/A').replace('_', ' ')}")
        
        # Calculate age if not provided
        age = data.get('age')
        if not age:
            if data.get("date_of_birth"):
                # Exact calculation from date string "YYYY-MM-DD"
                try:
                    import datetime
                    dob_parts = data["date_of_birth"].split("-")
                    year, month, day = int(dob_parts[0]), int(dob_parts[1]), int(dob_parts[2][:2])
                    today = datetime.date.today()
                    age = today.year - year - ((today.month, today.day) < (month, day))
                except (ValueError, IndexError):
                    pass
            elif data.get("year_of_birth"):
                age = datetime.date.today().year - int(data["year_of_birth"])
                
        lines.append(f"*Age:* {age if age is not None else 'N/A'}")

        if data.get('phone_number'):
            lines.append(f"*Phone:* {data.get('phone_number')}")

        return "\n".join(lines)

    def _format_medications(self, data: list) -> str:
        """Format medications list."""
        if not data:
            return "No medications found."

        lines = ["*Your Current Medications*", ""]

        for i, med in enumerate(data[:5], 1):  # Limit to 5 medications
            med_name = "Unknown Medication"
            
            req_prod = med.get('requested_product')
            if req_prod and isinstance(req_prod, dict) and req_prod.get('name'):
                med_name = req_prod.get('name')
            else:
                med_dict = med.get('medication', {})
                if isinstance(med_dict, dict) and med_dict.get('display'):
                    med_name = med_dict.get('display')
                elif med_dict and not isinstance(med_dict, dict):
                    med_name = str(med_dict)
                    
            lines.append(f"*{i}. {med_name}*")
            
            # Extract nested dosage text securely
            dosage_list = med.get('dosage_instruction', [])
            if dosage_list and isinstance(dosage_list, list) and isinstance(dosage_list[0], dict):
                instr = dosage_list[0]
                dosage_text = instr.get('text')
                if dosage_text:
                    lines.append(f"   Dosage: {dosage_text}")
                
                # Extract frequency/period if available
                timing = instr.get('timing', {})
                if timing and isinstance(timing, dict):
                    repeat = timing.get('repeat', {})
                    if repeat and isinstance(repeat, dict):
                        freq = repeat.get('frequency')
                        period = repeat.get('period')
                        unit = repeat.get('period_unit')
                        if freq is not None and period is not None:
                            lines.append(f"   Frequency: {freq} times every {period} {unit or 'unit'}")
                
                # Extract numeric dose if available
                dose_and_rate = instr.get('dose_and_rate')
                if dose_and_rate and isinstance(dose_and_rate, dict):
                    dq = dose_and_rate.get('dose_quantity')
                    if dq and isinstance(dq, dict):
                        val = dq.get('value')
                        unit_obj = dq.get('unit', {})
                        unit_str = ""
                        if isinstance(unit_obj, dict):
                            unit_str = unit_obj.get('display') or unit_obj.get('code') or ""
                        
                        if val is not None:
                            lines.append(f"   Dose: {val} {unit_str}")
                    
            if med.get('status'):
                lines.append(f"   Status: {str(med.get('status')).capitalize()}")
                
            if med.get('authored_on'):
                try:
                    date_str = str(med.get('authored_on')).split('T')[0]
                    lines.append(f"   Prescribed: {date_str}")
                except Exception:
                    pass
            lines.append("")

        if len(data) > 5:
            lines.append(f"... and {len(data) - 5} more medications")

        return "\n".join(lines)

    def _format_encounters(self, data: list) -> str:
        """Format encounters list."""
        if not data:
            return "No visits found."

        lines = ["*Your Recent Visits*", ""]

        for i, enc in enumerate(data[:5], 1):
            raw_class = enc.get('encounter_class', 'unknown').lower()
            encounter_class = ENCOUNTER_CLASS_MAP.get(raw_class, raw_class)
            lines.append(f"*{i}. Visit: {str(encounter_class).title()}*")
            
            period = enc.get('period', {})
            if period and isinstance(period, dict):
                start = period.get('start')
                if start:
                    date_str = str(start).split('T')[0]
                    lines.append(f"   Date: {date_str}")
                    
            facility = enc.get('facility', {})
            if facility and isinstance(facility, dict):
                lines.append(f"   Facility: {facility.get('name', 'Unknown Facility')}")
                
            if enc.get('status'):
                lines.append(f"   Status: {str(enc.get('status')).capitalize()}")
            lines.append("")

        return "\n".join(lines)

    def _format_main_menu(self, data: dict | None = None) -> dict:
        """Format main menu as interactive list."""
        return {
            "type": "list",
            "header": {
                "type": "text",
                "text": "Care Health Assistant",
            },
            "body": {
                "text": "What would you like to view?",
            },
            "footer": {
                "text": "Select an option below",
            },
            "action": {
                "button": "View Options",
                "sections": [
                    {
                        "title": "Health Records",
                        "rows": [
                            {"id": "records", "title": "My Records", "description": "View your basic health information"},
                            {"id": "medications", "title": "Medications", "description": "View your current medications"},
                        ],
                    },
                    {
                        "title": "Other",
                        "rows": [
                            {"id": "visits", "title": "Visits", "description": "View your recent visits"},
                            {"id": "help", "title": "Help", "description": "Get help using this service"},
                            {"id": "logout", "title": "Logout", "description": "End your session"},
                        ],
                    },
                ],
            },
        }

    def _format_auth_prompt(self, data: dict | None = None) -> str:
        """Format authentication prompt."""
        return (
            "Welcome to Care Health Assistant! 🔐\n\n"
            "To access your health records, please provide your date of birth in DD/MM/YYYY format.\n\n"
            "Example: 15/03/1990"
        )

    def _format_help(self, data: dict | None = None) -> str:
        """Format help message."""
        return (
            "*Care Health Assistant - Help*\n\n"
            "*Available Commands:*\n"
            "/records - View your health records\n"
            "/medications - View your medications\n"
            "/visits - View your recent visits\n"
            "/help - Show this help message\n"
            "/logout - End your session\n\n"
            "*Menu Navigation:*\n"
            "You can also use the interactive menu by tapping the buttons.\n\n"
            "*Security:*\n"
            "Your data is secure and only visible to you. "
            "Your session expires after 2 hours of inactivity."
        )

    def _format_generic(self, data: Any) -> str:
        """Format generic data as JSON."""
        return json.dumps(data, indent=2, default=str)[:1000]  # Limit length


    def fetch_data(self, user_id: str, query_type: str, **kwargs) -> dict:
        """
        Fetch data from Care APIs asynchronously via Celery.
        
        This method satisfies the BaseIMProvider interface.
        """
        patient_id = kwargs.get("patient_id")
        params = kwargs.get("params")
        return fetch_data_task.delay(
            user_id=user_id,
            query_type=query_type,
            patient_id=patient_id,
            params=params
        ).get(timeout=10)


    def authenticate_user(
        self,
        phone_number: str,
        date_of_birth: str | None = None
    ) -> dict[str, Any]:
        """
        Authenticate a user based on phone number and optional DOB.

        Args:
            phone_number: The user's WhatsApp phone number.
            date_of_birth: Optional date of birth for verification.

        Returns:
            dict: Authentication result.
        """
        result = auth_manager.authenticate(phone_number, date_of_birth)

        # Log authentication result
        if result["success"]:
            audit_logger.log_authentication_success(
                phone_number=phone_number,
                user_id=result.get("user_id"),
                user_type=result.get("user_type"),
            )
        else:
            if result.get("phone_not_found"):
                audit_logger.log_authentication_failure(
                    phone_number=phone_number,
                    reason="phone_not_found",
                )
            elif result.get("locked_out"):
                audit_logger.log_account_locked(
                    phone_number=phone_number,
                    lockout_duration=auth_manager.lockout_duration,
                    failed_attempts=auth_manager.max_attempts,
                )
            else:
                audit_logger.log_authentication_failure(
                    phone_number=phone_number,
                    reason="invalid_dob",
                    attempts_remaining=result.get("attempts_remaining"),
                )

        return result

    def verify_webhook(
        self,
        payload: dict,
        signature: str | None = None
    ) -> bool:
        """
        Verify WhatsApp webhook payload authenticity.

        Args:
            payload: The webhook payload.
            signature: Optional signature for verification.

        Returns:
            bool: True if webhook is verified.
        """
        # For WhatsApp, we use the verify token during subscription
        # The payload itself is signed by WhatsApp's signature
        if not signature:
            return True  # Accept all for now, implement HMAC verification if needed

        # TODO: Implement HMAC signature verification for production
        return True

    def is_authenticated_session(self, session_id: str) -> bool:
        """Check if a phone number has an active authenticated session."""
        return auth_manager.is_authenticated(session_id)

    def logout_user(self, phone_number: str) -> bool:
        """Log out a user and clear their session."""
        try:
            session = auth_manager.get_session(phone_number)
            if session:
                user_id = session.get("user_id")
                auth_manager.logout(phone_number)
                audit_logger.log_session_ended(user_id or "unknown", phone_number, "logout")
            return True
        except Exception as e:
            logger.error("Error logging out user %s: %s", phone_number, e)
            return False

    def process_command(
        self,
        phone_number: str,
        command: str,
        user_id: str | None = None,
        patient_id: str | None = None,
        facility_id: str | None = None,
    ) -> str | dict:
        """
        Process a user command.

        Args:
            phone_number: The user's phone number.
            command: The command to process.
            user_id: Optional authenticated user ID.
            patient_id: Optional patient ID.
            facility_id: Optional facility ID of the patient.

        Returns:
            str | dict: Response message.
        """
        commands = {
            "records": lambda: self._get_records_response(user_id, patient_id),
            "medications": lambda: self._get_medications_response(user_id, patient_id),
            "visits": lambda: self._get_encounters_response(user_id, patient_id),
            "help": lambda: self.format_response({"facility_id": facility_id}, "help"),
            "menu": lambda: self.format_response({"facility_id": facility_id}, "menu"),
            "logout": lambda: self._handle_logout(phone_number),
        }

        handler = commands.get(command.lower())
        if handler:
            return handler()

        return "Unknown command. Type /help for available commands or use the menu."

    def _get_data_response(
        self, 
        user_id: str | None, 
        patient_id: str | None, 
        query_type: str, 
        error_label: str
    ) -> str:
        """Generic helper to fetch and format data."""
        if not user_id:
            return "Please authenticate first."

        # For patient users, use their patient_id
        target_patient_id = patient_id or user_id

        result = self.fetch_data(user_id, query_type, patient_id=target_patient_id)

        if result.get("success"):
            return self.format_response(result.get("data"), query_type)
        return f"Error: {result.get('error', f'Failed to fetch {error_label}')}"

    def _get_records_response(self, user_id: str | None, patient_id: str | None) -> str:
        """Get formatted records response."""
        return self._get_data_response(user_id, patient_id, "records", "records")

    def _get_medications_response(self, user_id: str | None, patient_id: str | None) -> str:
        """Get formatted medications response."""
        return self._get_data_response(user_id, patient_id, "medications", "medications")

    def _get_encounters_response(self, user_id: str | None, patient_id: str | None) -> str:
        """Get formatted encounters/visits response."""
        return self._get_data_response(user_id, patient_id, "encounters", "visits")

    def _handle_logout(self, phone_number: str) -> str:
        """Handle logout command."""
        self.logout_user(phone_number)
        return "You have been logged out. Thank you for using Care Health Assistant!"


# Singleton instance
whatsapp_provider = WhatsAppProvider()
