"""
WhatsApp Webhook Handler for IM Wrapper Plugin.

Handles incoming WhatsApp webhook events:
- Verification (GET requests during webhook setup)
- Incoming messages (POST requests)
- Authentication flow management
- Command processing

Request Lifecycle:
Incoming WhatsApp message → Webhook handler → Auth check → 
Redis cache check → Celery async fetch (if needed) → 
PII sanitizer → Audit log → Format & send response
"""

import json
import logging
from typing import Any

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from rest_framework import status

from im_wrapper_poc.providers.whatsapp import whatsapp_provider
from im_wrapper_poc.auth import auth_manager
from im_wrapper_poc.audit import audit_logger

logger = logging.getLogger(__name__)


@require_http_methods(["GET"])
def whatsapp_webhook_verify(request) -> HttpResponse:
    """
    Handle WhatsApp webhook verification (GET request).

    WhatsApp sends a GET request with challenge during webhook setup.
    We need to verify the token and return the challenge.

    Query params:
    - hub.mode: Should be "subscribe"
    - hub.verify_token: Should match our verify token
    - hub.challenge: Challenge string to return
    """
    try:
        mode = request.GET.get("hub.mode")
        token = request.GET.get("hub.verify_token")
        challenge = request.GET.get("hub.challenge")

        # Verify subscription request
        if mode == "subscribe" and token == whatsapp_provider.webhook_verify_token:
            logger.info("WhatsApp webhook verified successfully")
            return HttpResponse(challenge, status=status.HTTP_200_OK)

        logger.warning(
            "WhatsApp webhook verification failed: mode=%s, token_valid=%s",
            mode,
            token == whatsapp_provider.webhook_verify_token,
        )
        return HttpResponse("Verification failed", status=status.HTTP_403_FORBIDDEN)

    except Exception as e:
        logger.error("Error verifying WhatsApp webhook: %s", e)
        return HttpResponse("Error", status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@csrf_exempt
@require_http_methods(["POST"])
def whatsapp_webhook_receive(request) -> HttpResponse:
    """
    Handle incoming WhatsApp messages (POST request).

    Processes the webhook payload, handles authentication,
    and responds to user queries.
    """
    try:
        # Parse payload
        payload = json.loads(request.body)
        logger.debug("Received WhatsApp webhook: %s", payload)

        # Process the message
        result = whatsapp_provider.receive_message(payload)

        if not result.get("valid"):
            logger.warning("Invalid message received: %s", result.get("message"))
            return HttpResponse("OK", status=status.HTTP_200_OK)

        phone_number = result["sender_id"]
        message_text = result["message_text"]
        message_type = result["message_type"]

        # Process the message and get response
        response = process_message(phone_number, message_text, message_type)

        # Send response back to user
        if isinstance(response, dict):
            # Interactive message
            whatsapp_provider.send_message(
                phone_number,
                response,
                message_type="interactive",
            )
        else:
            # Text message
            whatsapp_provider.send_message(
                phone_number,
                str(response),
                message_type="text",
            )

        return HttpResponse("OK", status=status.HTTP_200_OK)

    except json.JSONDecodeError as e:
        logger.error("Invalid JSON in webhook payload: %s", e)
        return HttpResponse("Invalid JSON", status=status.HTTP_400_BAD_REQUEST)

    except Exception as e:
        logger.error("Error processing WhatsApp webhook: %s", e, exc_info=True)
        audit_logger.log_error(
            error_type="WEBHOOK_PROCESSING_ERROR",
            error_message=str(e),
        )
        return HttpResponse("Error", status=status.HTTP_500_INTERNAL_SERVER_ERROR)


def process_message(
    phone_number: str,
    message_text: str,
    message_type: str,
) -> str | dict:
    """
    Process an incoming message and generate a response.

    Args:
        phone_number: The sender's phone number.
        message_text: The message content.
        message_type: Type of message (text, interactive, etc.).

    Returns:
        str | dict: Response to send back to user.
    """
    message_text = message_text.strip()

    # Check if user is authenticated
    is_authenticated = auth_manager.is_authenticated(phone_number)
    session = auth_manager.get_session(phone_number) if is_authenticated else None

    # Handle authentication flow
    if not is_authenticated:
        return handle_authentication_flow(phone_number, message_text)

    # User is authenticated - process commands
    user_id = session.get("user_id")
    user_type = session.get("user_type")

    # Get patient_id for patient_users
    patient_id = None
    if user_type == "patient_user":
        # Get patient_id from session or fetch it
        session_data = auth_manager.get_session(phone_number)
        if session_data and "patient_id" in session_data:
            patient_id = session_data["patient_id"]

    # Handle menu/selection
    if message_type == "interactive":
        # Handle interactive menu selection
        selection = message_text.lower()
        if selection in ["records", "medications", "procedures", "visits", "help", "logout"]:
            return whatsapp_provider.process_command(
                phone_number, selection, user_id, patient_id
            )
        return "Invalid selection. Please use the menu or type /help."

    # Handle text commands
    if message_text.startswith("/"):
        command = message_text[1:].split()[0].lower()
        return whatsapp_provider.process_command(
            phone_number, command, user_id, patient_id
        )

    # Default - show main menu
    return whatsapp_provider.format_response({}, "menu")


def handle_authentication_flow(phone_number: str, message_text: str) -> str | dict:
    """
    Handle the authentication flow for a new user.

    Args:
        phone_number: The user's phone number.
        message_text: The message content (potentially DOB).

    Returns:
        str | dict: Response to send back to user.
    """
    # Check if this looks like a DOB (contains numbers and / or -)
    is_dob_format = any(char.isdigit() for char in message_text) and (
        "/" in message_text or "-" in message_text
    )

    if is_dob_format:
        # Attempt authentication with DOB
        result = whatsapp_provider.authenticate_user(phone_number, message_text)

        if result["success"]:
            # Authentication successful - show menu
            return whatsapp_provider.format_response({}, "menu")
        else:
            # Authentication failed - return error message
            return result["message"]
    else:
        # Not a DOB - prompt for authentication
        return whatsapp_provider.format_response({}, "auth_prompt")


def whatsapp_webhook_status(request) -> JsonResponse:
    """Return webhook status information."""
    return JsonResponse({
        "status": "active",
        "provider": "whatsapp",
        "webhook_url": "/api/care_im_wrapper/whatsapp/webhook",
    })
