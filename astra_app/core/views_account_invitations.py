from django.contrib.auth.decorators import permission_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse_lazy
from django.views.decorators.http import require_safe

from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.views_utils import url_template


@require_safe
@permission_required(ASTRA_ADD_MEMBERSHIP, login_url=reverse_lazy("users"))
def account_invitations_upload(request: HttpRequest) -> HttpResponse:
    """Vue shell for the CSV upload, preview and send flow; the work happens in the invitations API."""
    return render(request, "core/account_invitations_upload.html")


@require_safe
@permission_required(ASTRA_ADD_MEMBERSHIP, login_url=reverse_lazy("users"))
def account_invitations_vue(request: HttpRequest) -> HttpResponse:
    """Vue shell for the invitations list; the tables load from the invitations API."""
    return render(
        request,
        "core/account_invitations_vue.html",
        {
            "resend_api_url_template": url_template("api-account-invitations-resend", pk="invitation_id"),
            "dismiss_api_url_template": url_template("api-account-invitations-dismiss", pk="invitation_id"),
        },
    )
