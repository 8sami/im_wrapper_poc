from django.conf import settings
from django.http import HttpResponse
from django.urls import path
from rest_framework.routers import DefaultRouter, SimpleRouter

from im_wrapper_poc.api.viewsets import BaseViewSet
from im_wrapper_poc.webhooks.whatsapp import (
    whatsapp_webhook,
    whatsapp_webhook_status,
)


def health_check(request):
    """Simple health check endpoint."""
    return HttpResponse("OK", content_type="text/plain")


def hello_endpoint(request):
    """Hello endpoint for plugin verification."""
    return HttpResponse(
        '{"message": "Hello from Care IM Wrapper Plugin!"}',
        content_type="application/json"
    )


app_name = "im_wrapper_poc"

router = DefaultRouter() if settings.DEBUG else SimpleRouter()
router.register(r"", BaseViewSet, basename="im_wrapper_poc")

urlpatterns = [
    # Health check
    path("health", health_check, name="health"),
    path("hello", hello_endpoint, name="hello"),

    # WhatsApp webhook — single endpoint handles both GET (verify) and POST (messages)
    path("whatsapp/webhook", whatsapp_webhook, name="whatsapp-webhook"),
    path("whatsapp/status", whatsapp_webhook_status, name="whatsapp-status"),
] + router.urls
