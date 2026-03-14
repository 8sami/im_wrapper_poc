"""
BaseIMProvider - Abstract base class for IM providers.

This module defines the interface that all IM providers (WhatsApp, Telegram, etc.)
must implement to integrate with the Care IM Wrapper plugin.
"""

from abc import ABC, abstractmethod
from typing import Any


class BaseIMProvider(ABC):
    """
    Abstract base class for Instant Messaging providers.

    All IM provider implementations must inherit from this class and implement
    the abstract methods defined here. This ensures a consistent interface
    across different messaging platforms.
    """

    provider_name: str = ""

    @abstractmethod
    def send_message(self, recipient_id: str, message: str | dict, message_type: str = "text") -> bool:
        """
        Send a message to a recipient.

        Args:
            recipient_id: The unique identifier of the recipient (e.g., phone number).
            message: The message content (text or structured dict for interactive messages).
            message_type: Type of message ('text', 'interactive', 'template').

        Returns:
            bool: True if message was sent successfully, False otherwise.
        """
        pass

    @abstractmethod
    def receive_message(self, payload: dict) -> dict[str, Any]:
        """
        Process incoming message webhook payload.

        Args:
            payload: The raw webhook payload from the provider.

        Returns:
            dict: Normalized message data containing:
                - sender_id: Unique identifier of the sender
                - message_text: The text content of the message
                - message_type: Type of message received
                - timestamp: When the message was received
                - metadata: Additional provider-specific data
        """
        pass

    @abstractmethod
    def format_response(self, data: dict, response_type: str) -> str | dict:
        """
        Format data into a user-friendly response message.

        Args:
            data: The raw data to format (patient records, medications, etc.).
            response_type: Type of response ('records', 'medications', 'procedures', etc.).

        Returns:
            str | dict: Formatted message (text or structured for interactive menus).
        """
        pass

    @abstractmethod
    def fetch_data(self, user_id: str, query_type: str, **kwargs) -> dict:
        """
        Fetch data from Care APIs via service account.

        Args:
            user_id: The authenticated user's ID.
            query_type: Type of data to fetch ('records', 'medications', 'procedures').
            **kwargs: Additional query parameters.

        Returns:
            dict: The fetched data.
        """
        pass

    @abstractmethod
    def authenticate_user(self, phone_number: str, date_of_birth: str | None = None) -> dict[str, Any]:
        """
        Authenticate a user based on phone number and optional DOB verification.

        Args:
            phone_number: The user's phone number from the messaging platform.
            date_of_birth: Optional date of birth for additional verification.

        Returns:
            dict: Authentication result containing:
                - success: bool
                - user_id: str | None
                - user_type: str | None ('patient', 'staff')
                - requires_dob: bool
                - message: str
        """
        pass

    @abstractmethod
    def verify_webhook(self, payload: dict, signature: str | None = None) -> bool:
        """
        Verify the authenticity of a webhook request.

        Args:
            payload: The webhook payload.
            signature: Optional signature for verification.

        Returns:
            bool: True if webhook is verified, False otherwise.
        """
        pass

    def is_authenticated_session(self, session_id: str) -> bool:
        """
        Check if a session is currently authenticated.

        Args:
            session_id: The unique session identifier.

        Returns:
            bool: True if session is authenticated, False otherwise.
        """
        # Default implementation - subclasses can override
        return False
