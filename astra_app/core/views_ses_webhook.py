import json
import logging
from typing import Any, override

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django_ses.utils.sns import SES_REGEX_CERT_URL
from django_ses.views import SESEventWebhookView

from core.rate_limit import allow_request, request_client_ip
from core.views_utils import json_error

logger = logging.getLogger(__name__)


class AstraSESEventWebhookView(SESEventWebhookView):
    """django-ses's SNS webhook, hardened for a publicly reachable endpoint.

    Anyone with an AWS account can publish validly signed SNS messages, so before any outbound
    fetch we check that the message names one of our topics and a genuine SNS certificate URL,
    and we throttle callers.
    """

    @override
    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not allow_request(
            scope="ses.event_webhook",
            key_parts=[request_client_ip(request)],
            limit=settings.SES_EVENT_WEBHOOK_RATE_LIMIT,
            window_seconds=settings.SES_EVENT_WEBHOOK_RATE_LIMIT_WINDOW_SECONDS,
        ):
            return json_error("Too many requests.", status=429)
        try:
            body = json.loads(request.body)
        except (ValueError, RecursionError):
            return json_error("Invalid JSON.", status=400)
        if not isinstance(body, dict):
            return json_error("Expected a JSON object.", status=400)
        return super().post(request, *args, **kwargs)

    @override
    def verify_event_message(self, notification: dict[str, Any]) -> bool:
        # Upstream verifies the signature first, which downloads and caches whatever certificate
        # URL the sender names; reject untrusted topics and non-SNS certificate URLs beforehand.
        return (
            self.verify_event_topic(notification)
            and bool(SES_REGEX_CERT_URL.match(str(notification.get("SigningCertURL", ""))))
            and super().verify_event_message(notification)
        )

    @override
    def handle_received(self, notification: dict[str, Any], message: dict[str, Any]) -> None:
        # Astra does not process inbound mail; upstream assumes a "mail" key and crashes without it.
        logger.info("Ignoring inbound SES notification")
