"""
WhatsApp Webhook Handler for IM Wrapper Plugin.

Handles incoming WhatsApp webhook events:
- GET: Verification handshake (called once by Meta during webhook setup)
- POST: Incoming messages (called for every user message)
- Authentication flow management
- Command processing

Single-endpoint design (industry standard):
  The same URL is used for both the Meta verification handshake (GET)
  and live message delivery (POST). Configure the one URL in Meta's
  Developer Console → WhatsApp → Configuration → Webhook.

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
from rest_framework import status

from im_wrapper_poc.providers.whatsapp import whatsapp_provider
from im_wrapper_poc.auth import auth_manager
from im_wrapper_poc.audit import audit_logger

logger = logging.getLogger(__name__)


@csrf_exempt
def whatsapp_webhook(request) -> HttpResponse:
    """
    Unified WhatsApp webhook handler.

    GET  — Handles Meta's one-time verification handshake during webhook setup.
           Meta sends hub.mode, hub.verify_token, and hub.challenge.
           We respond with the challenge to confirm ownership of the URL.

    POST — Handles all live incoming messages and status updates from Meta.
           Processes the payload, manages auth, and sends replies.
    """
    if request.method == "GET":
        try:
            mode = request.GET.get("hub.mode")
            token = request.GET.get("hub.verify_token")
            challenge = request.GET.get("hub.challenge")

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

    elif request.method == "POST":
        try:
            payload = json.loads(request.body)
            logger.debug("Received WhatsApp webhook: %s", payload)

            result = whatsapp_provider.receive_message(payload)

            if not result.get("valid"):
                if result.get("is_status"):
                    logger.debug("Status update ignored: %s", result.get("message"))
                else:
                    logger.warning("Invalid message received: %s", result.get("message"))
                return HttpResponse("OK", status=status.HTTP_200_OK)

            phone_number = result["sender_id"]
            message_text = result["message_text"]
            message_type = result["message_type"]

            response = process_message(phone_number, message_text, message_type)

            if isinstance(response, dict):
                whatsapp_provider.send_message(
                    phone_number,
                    response,
                    message_type="interactive",
                )
            else:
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

    return HttpResponse("Method Not Allowed", status=status.HTTP_405_METHOD_NOT_ALLOWED)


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
    facility_id = session.get("facility_id")

    # Get patient_id for patient_users
    patient_id = None
    if user_type == "patient_user":
        # Get patient_id from session or fetch it
        if session and "patient_id" in session:
            patient_id = session["patient_id"]

    # Handle menu/selection
    if message_type == "interactive":
        # Handle interactive menu selection
        selection = message_text.lower()
        if selection in ["records", "medications", "visits", "help", "logout"]:
            return whatsapp_provider.process_command(
                phone_number, selection, user_id, patient_id, facility_id
            )
        return "Invalid selection. Please use the menu or type /help."

    # Handle text commands
    if message_text.startswith("/"):
        command = message_text[1:].split()[0].lower()
        return whatsapp_provider.process_command(
            phone_number, command, user_id, patient_id, facility_id
        )

    # Default - show main menu
    return whatsapp_provider.format_response({"facility_id": facility_id}, "menu")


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
            user_info = result.get("user_info", {})
            return whatsapp_provider.format_response({"facility_id": user_info.get("facility_id")}, "menu")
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
