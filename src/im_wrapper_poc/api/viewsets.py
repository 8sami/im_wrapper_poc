from rest_framework.viewsets import GenericViewSet
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated

from im_wrapper_poc.auth import auth_manager
from im_wrapper_poc.cache import cache_manager
from im_wrapper_poc.providers.whatsapp import whatsapp_provider
from im_wrapper_poc.audit import audit_logger


class BaseViewSet(GenericViewSet):
    """
    Base viewset for IM Wrapper plugin API endpoints.
    """

    @action(
        detail=False,
        methods=["get"],
        url_path="hello",
        permission_classes=[AllowAny]
    )
    def hello(self, request, *args, **kwargs):
        """Hello endpoint for plugin verification."""
        return Response({
            "message": "Hello from Care IM Wrapper Plugin!",
            "status": "active",
            "provider": "whatsapp",
        })

    @action(detail=False, methods=["get"], url_path="status")
    def status(self, request, *args, **kwargs):
        """Get plugin status and configuration."""
        from plug_config import manager

        config = manager.get_config().get("im_wrapper_poc", {})

        # Return non-sensitive config
        return Response({
            "status": "active",
            "provider": "whatsapp",
            "pii_sanitization_enabled": config.get("IM_WRAPPER_ENABLE_PII_SANITIZATION", True),
            "audit_logging_enabled": config.get("IM_WRAPPER_ENABLE_AUDIT_LOGGING", True),
            "test_mode": config.get("IM_WRAPPER_TEST_MODE", False),
        })

    @action(detail=False, methods=["post"], url_path="auth/check")
    def check_auth(self, request, *args, **kwargs):
        """
        Check if a phone number is authenticated.

        Request body:
        - phone_number: str
        """
        phone_number = request.data.get("phone_number")
        if not phone_number:
            return Response(
                {"error": "phone_number is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        is_auth = auth_manager.is_authenticated(phone_number)
        session = auth_manager.get_session(phone_number) if is_auth else None

        return Response({
            "authenticated": is_auth,
            "user_id": session.get("user_id") if session else None,
            "user_type": session.get("user_type") if session else None,
        })

    @action(detail=False, methods=["post"], url_path="cache/clear")
    def clear_cache(self, request, *args, **kwargs):
        """
        Clear cache for a user.

        Request body:
        - user_id: str
        """
        user_id = request.data.get("user_id")
        if not user_id:
            return Response(
                {"error": "user_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        success = cache_manager.clear_user_cache(user_id)
        return Response({
            "success": success,
            "message": "Cache cleared" if success else "Failed to clear cache",
        })

    @action(detail=False, methods=["post"], url_path="logout")
    def logout(self, request, *args, **kwargs):
        """
        Logout a user by phone number.

        Request body:
        - phone_number: str
        """
        phone_number = request.data.get("phone_number")
        if not phone_number:
            return Response(
                {"error": "phone_number is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        success = whatsapp_provider.logout_user(phone_number)
        return Response({
            "success": success,
            "message": "Logged out successfully" if success else "Failed to logout",
        })
