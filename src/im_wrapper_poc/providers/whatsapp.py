"""
WhatsAppProvider - WhatsApp Business API implementation for IM Wrapper.

Implements the BaseIMProvider interface for WhatsApp Business Platform.
Supports interactive menus (buttons/lists) and command-based fallback.
"""

import json
import logging
from typing import Any

import requests
from django.conf import settings

from im_wrapper_poc.base import BaseIMProvider
from im_wrapper_poc.auth import auth_manager
from im_wrapper_poc.cache import cache_manager
from im_wrapper_poc.tasks import fetch_data_task
from im_wrapper_poc.audit import audit_logger

logger = logging.getLogger(__name__)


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
            response_type: Type of response ('records', 'medications', 'procedures', etc.).

        Returns:
            str | dict: Formatted message (text or interactive).
        """
        formatters = {
            "records": self._format_records,
            "medications": self._format_medications,
            "procedures": self._format_procedures,
            "encounters": self._format_encounters,
            "observations": self._format_observations,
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
        lines.append(f"*Name:* {data.get('name', 'N/A')}")
        lines.append(f"*Gender:* {data.get('gender', 'N/A')}")
        lines.append(f"*Blood Group:* {data.get('blood_group', 'N/A')}")
        lines.append(f"*Age:* {data.get('age', 'N/A')}")

        if data.get('phone_number'):
            lines.append(f"*Phone:* {data.get('phone_number')}")

        return "\n".join(lines)

    def _format_medications(self, data: list) -> str:
        """Format medications list."""
        if not data:
            return "No medications found."

        lines = ["*Your Current Medications*", ""]

        for i, med in enumerate(data[:5], 1):  # Limit to 5 medications
            lines.append(f"*{i}. {med.get('medication', 'Unknown Medication')}*")
            if med.get('dosage'):
                lines.append(f"   Dosage: {med.get('dosage')}")
            if med.get('frequency'):
                lines.append(f"   Frequency: {med.get('frequency')}")
            if med.get('status'):
                lines.append(f"   Status: {med.get('status')}")
            lines.append("")

        if len(data) > 5:
            lines.append(f"... and {len(data) - 5} more medications")

        return "\n".join(lines)

    def _format_procedures(self, data: list) -> str:
        """Format procedures list."""
        if not data:
            return "No procedures found."

        lines = ["*Your Procedures*", ""]

        for i, proc in enumerate(data[:5], 1):
            lines.append(f"*{i}. {proc.get('procedure_name', 'Unknown Procedure')}*")
            if proc.get('performed_date'):
                lines.append(f"   Date: {proc.get('performed_date')}")
            if proc.get('facility'):
                lines.append(f"   Facility: {proc.get('facility')}")
            if proc.get('status'):
                lines.append(f"   Status: {proc.get('status')}")
            lines.append("")

        if len(data) > 5:
            lines.append(f"... and {len(data) - 5} more procedures")

        return "\n".join(lines)

    def _format_encounters(self, data: list) -> str:
        """Format encounters list."""
        if not data:
            return "No visits found."

        lines = ["*Your Recent Visits*", ""]

        for i, enc in enumerate(data[:5], 1):
            lines.append(f"*{i}. Visit: {enc.get('encounter_type', 'N/A')}*")
            if enc.get('period_start'):
                lines.append(f"   Date: {enc.get('period_start')}")
            if enc.get('facility'):
                lines.append(f"   Facility: {enc.get('facility')}")
            if enc.get('status'):
                lines.append(f"   Status: {enc.get('status')}")
            lines.append("")

        return "\n".join(lines)

    def _format_observations(self, data: list) -> str:
        """Format observations/lab results."""
        if not data:
            return "No results found."

        lines = ["*Your Lab Results*", ""]

        for i, obs in enumerate(data[:5], 1):
            lines.append(f"*{i}. {obs.get('observation_type', 'Unknown')}*")
            if obs.get('value'):
                lines.append(f"   Value: {obs.get('value')} {obs.get('unit', '')}")
            if obs.get('effective_date'):
                lines.append(f"   Date: {obs.get('effective_date')}")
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
                            {"id": "procedures", "title": "Procedures", "description": "View your medical procedures"},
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
            "/procedures - View your procedures\n"
            "/visits - View your recent visits\n"
            "/help - Show this help message\n"
            "/logout - End your session\n\n"
            "*Menu Navigation:*\n"
            "You can also use the interactive menu by tapping the buttons.\n\n"
            "*Security:*\n"
            "Your data is secure and only visible to you. "
            "Your session expires after 30 minutes of inactivity."
        )

    def _format_generic(self, data: Any) -> str:
        """Format generic data as JSON."""
        return json.dumps(data, indent=2, default=str)[:1000]  # Limit length

    def fetch_data(
        self,
        user_id: str,
        query_type: str,
        **kwargs
    ) -> dict:
        """
        Fetch data from Care APIs asynchronously.

        Args:
            user_id: The authenticated user's ID.
            query_type: Type of data to fetch.
            **kwargs: Additional query parameters.

        Returns:
            dict: Async task result or cached data.
        """
        # Check cache first
        cached = cache_manager.get(user_id, query_type)
        if cached:
            return {"success": True, "data": cached["data"], "source": "cache"}

        # Trigger async fetch
        patient_id = kwargs.get("patient_id")
        task = fetch_data_task.delay(user_id, query_type, patient_id, kwargs.get("params"))

        return {
            "success": True,
            "async": True,
            "task_id": task.id,
            "message": "Your request is being processed. You'll receive the results shortly.",
        }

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
                    lockout_duration=15,
                    failed_attempts=3,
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
    ) -> str | dict:
        """
        Process a user command.

        Args:
            phone_number: The user's phone number.
            command: The command to process.
            user_id: Optional authenticated user ID.
            patient_id: Optional patient ID.

        Returns:
            str | dict: Response message.
        """
        commands = {
            "records": lambda: self._get_records_response(user_id, patient_id),
            "medications": lambda: self._get_medications_response(user_id, patient_id),
            "procedures": lambda: self._get_procedures_response(user_id, patient_id),
            "visits": lambda: self._get_encounters_response(user_id, patient_id),
            "help": lambda: self.format_response({}, "help"),
            "menu": lambda: self.format_response({}, "menu"),
            "logout": lambda: self._handle_logout(phone_number),
        }

        handler = commands.get(command.lower())
        if handler:
            return handler()

        return "Unknown command. Type /help for available commands or use the menu."

    def _get_records_response(self, user_id: str | None, patient_id: str | None) -> str:
        """Get formatted records response."""
        if not user_id:
            return "Please authenticate first."

        # For patient users, use their patient_id
        target_patient_id = patient_id or user_id

        result = fetch_data_task.delay(
            user_id=user_id,
            query_type="records",
            patient_id=target_patient_id,
        ).get(timeout=10)  # Wait for result (sync for immediate response)

        if result.get("success"):
            return self.format_response(result.get("data"), "records")
        return f"Error: {result.get('error', 'Failed to fetch records')}"

    def _get_medications_response(self, user_id: str | None, patient_id: str | None) -> str:
        """Get formatted medications response."""
        if not user_id:
            return "Please authenticate first."

        target_patient_id = patient_id or user_id

        result = fetch_data_task.delay(
            user_id=user_id,
            query_type="medications",
            patient_id=target_patient_id,
        ).get(timeout=10)

        if result.get("success"):
            return self.format_response(result.get("data"), "medications")
        return f"Error: {result.get('error', 'Failed to fetch medications')}"

    def _get_procedures_response(self, user_id: str | None, patient_id: str | None) -> str:
        """Get formatted procedures response."""
        if not user_id:
            return "Please authenticate first."

        target_patient_id = patient_id or user_id

        result = fetch_data_task.delay(
            user_id=user_id,
            query_type="procedures",
            patient_id=target_patient_id,
        ).get(timeout=10)

        if result.get("success"):
            return self.format_response(result.get("data"), "procedures")
        return f"Error: {result.get('error', 'Failed to fetch procedures')}"

    def _get_encounters_response(self, user_id: str | None, patient_id: str | None) -> str:
        """Get formatted encounters/visits response."""
        if not user_id:
            return "Please authenticate first."

        target_patient_id = patient_id or user_id

        result = fetch_data_task.delay(
            user_id=user_id,
            query_type="encounters",
            patient_id=target_patient_id,
        ).get(timeout=10)

        if result.get("success"):
            return self.format_response(result.get("data"), "encounters")
        return f"Error: {result.get('error', 'Failed to fetch visits')}"

    def _handle_logout(self, phone_number: str) -> str:
        """Handle logout command."""
        self.logout_user(phone_number)
        return "You have been logged out. Thank you for using Care Health Assistant!"


# Singleton instance
whatsapp_provider = WhatsAppProvider()
