import logging

from django.db import connection
from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET

from core.logging_extras import current_exception_log_fields

logger = logging.getLogger(__name__)


@require_GET
def healthz(_request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok"})


@require_GET
def readyz(_request: HttpRequest) -> JsonResponse:
    try:
        # A query: an already open connection to a database that is gone still counts as "ensured".
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        logger.exception(
            "Health check readyz failed",
            extra=current_exception_log_fields(),
        )
        return JsonResponse({"status": "not ready"}, status=503)

    return JsonResponse({"status": "ready", "database": "ok"})