import datetime

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from core.membership_minutes import build_minutes_data
from core.permissions import (
    MEMBERSHIP_PERMISSIONS,
    json_permission_required_any,
    page_permission_required_any,
)
from core.public_urls import build_public_absolute_url
from core.text import normalize_str
from core.views_utils import (
    json_error,
    json_get_only,
    url_template,
)

# Cap the minutes range to keep aggregation bounded (about 18 months).
MEMBERSHIP_MINUTES_MAX_RANGE_DAYS = 550


def _parse_membership_minutes_range(request: HttpRequest) -> tuple[datetime.date, datetime.date]:
    """Validate ?start=/?end= (YYYY-MM-DD). Raises ValueError on invalid input."""
    raw_start = normalize_str(request.GET.get("start"))
    raw_end = normalize_str(request.GET.get("end"))
    if not raw_start or not raw_end:
        raise ValueError("Both start and end dates are required.")
    try:
        start_date = datetime.date.fromisoformat(raw_start)
        end_date = datetime.date.fromisoformat(raw_end)
    except ValueError as exc:
        raise ValueError("Dates must be in YYYY-MM-DD format.") from exc
    if start_date > end_date:
        raise ValueError("Start date must not be after end date.")
    if end_date > timezone.localdate():
        raise ValueError("End date must not be in the future.")
    if (end_date - start_date).days > MEMBERSHIP_MINUTES_MAX_RANGE_DAYS:
        raise ValueError(f"Date range must not exceed {MEMBERSHIP_MINUTES_MAX_RANGE_DAYS} days.")
    return start_date, end_date


@require_safe
@page_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_minutes(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "core/membership_minutes_vue.html",
        {
            "api_url": reverse("api-membership-minutes"),
            # The minutes are pasted into documents, so they link requests absolutely.
            "request_url_template": build_public_absolute_url(
                url_template("membership-request-detail", pk="request_id"),
                on_missing="relative",
            ),
        },
    )


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_minutes_api(request: HttpRequest) -> JsonResponse:
    try:
        start_date, end_date = _parse_membership_minutes_range(request)
    except ValueError as exc:
        return json_error(str(exc), status=400)

    return JsonResponse(build_minutes_data(start_date, end_date))
