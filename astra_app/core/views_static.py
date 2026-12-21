from pathlib import Path

import markdown
from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_GET

from core.agreements import render_agreement_markdown
from core.auth_throttle import freeipa_cost_budget_error
from core.freeipa.agreement import FreeIPAFASAgreement


@require_GET
def privacy_policy(request: HttpRequest) -> HttpResponse:
    policy_path = Path(settings.BASE_DIR).parent / "docs" / "privacy-policy.md"

    try:
        raw = policy_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise Http404("Privacy policy not available.") from exc

    html = markdown.markdown(raw, extensions=["extra", "sane_lists"])

    return render(
        request,
        "core/legal_markdown.html",
        {
            "title": "Privacy Policy",
            # Content is repository-managed and not user-supplied.
            "content_html": mark_safe(html),
        },
    )


@require_GET
def coc_redirect(request: HttpRequest) -> HttpResponse:
    cn = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN
    return redirect("agreement-detail", cn=cn)


@require_GET
def robots_txt(_request: HttpRequest) -> HttpResponse:
    return HttpResponse("User-agent: *\nDisallow: /\n", content_type="text/plain")


@require_GET
def security_txt(_request: HttpRequest) -> HttpResponse:
    """RFC 9116 contact file. Not served until the operator sets an expiry, so it can't go stale unnoticed."""
    if not settings.SECURITY_TXT_EXPIRES:
        raise Http404("security.txt is not configured.")
    lines = [
        f"Contact: mailto:{settings.SECURITY_TXT_CONTACT}",
        f"Expires: {settings.SECURITY_TXT_EXPIRES}",
        "Preferred-Languages: en",
        f"Canonical: {settings.PUBLIC_BASE_URL.rstrip('/')}/.well-known/security.txt",
    ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


class _LookupRefused(Exception):
    """Raised from `FreeIPAFASAgreement.get`'s `before_fetch` hook to answer with `response` instead."""

    def __init__(self, response: HttpResponse) -> None:
        super().__init__()
        self.response = response


@require_GET
def agreement_detail(request: HttpRequest, cn: str) -> HttpResponse:
    def charge_lookup() -> None:
        # Public, and every unknown cn is a FreeIPA lookup; cached ones cost nothing, so aren't charged.
        cost_error = freeipa_cost_budget_error(
            request,
            endpoint="agreement-detail",
            message="Too many requests. Please try again later.",
            site_wide_ceiling=True,
        )
        if cost_error is not None:
            raise _LookupRefused(HttpResponse(cost_error[1], status=cost_error[0], content_type="text/plain"))

    try:
        agreement = FreeIPAFASAgreement.get(cn, before_fetch=charge_lookup)
    except _LookupRefused as refused:
        return refused.response
    if not agreement or not agreement.enabled:
        raise Http404("Agreement not found.")

    return render(
        request,
        "core/legal_markdown.html",
        {
            "title": agreement.cn,
            "content_html": render_agreement_markdown(agreement.description),
        },
    )
