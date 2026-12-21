from email.utils import parseaddr

import sentry_sdk
from django.conf import settings
from django.templatetags.static import static
from django.urls import reverse

from core.build_info import get_build_sha
from core.freeipa.utils import normalize_freeipa_name
from core.membership import get_membership_review_badge_counts
from core.models import AccountInvitation
from core.permissions import (
    membership_review_permissions,
)
from core.views_utils import get_username, url_template


def membership_review(request) -> dict[str, object]:
    # Some template-tag tests render templates with a minimal request object.
    if not hasattr(request, "user"):
        return dict(membership_review_permissions(user=object()))

    user = request.user
    perms: dict[str, object] = dict(membership_review_permissions(user=user))

    # Requests UI + approve/reject/ignore is guarded by "add".
    if perms["membership_can_add"]:
        badge_counts = get_membership_review_badge_counts()
        perms["membership_requests_pending_count"] = badge_counts["pending_count"]
        perms["membership_requests_on_hold_count"] = badge_counts["on_hold_count"]
        perms["account_invitations_accepted_count"] = AccountInvitation.objects.filter(
            dismissed_at__isnull=True,
            accepted_at__isnull=False,
        ).count()

    return perms


def build_info(_request) -> dict[str, object]:
    sentry_browser_bundle_src = ""
    sentry_browser_config: dict[str, object] | None = None
    sentry_trace = ""
    sentry_baggage = ""
    if settings.SENTRY_DSN:
        sentry_browser_bundle_src = "src/entrypoints/sentryBrowser.ts"
        sentry_browser_config = {
            "dsn": settings.SENTRY_DSN,
            "environment": settings.SENTRY_ENVIRONMENT,
            "release": settings.SENTRY_RELEASE,
            "sendDefaultPii": False,
            "tracesSampleRate": settings.SENTRY_TRACES_SAMPLE_RATE,
            "replaysSessionSampleRate": settings.SENTRY_REPLAY_SESSION_SAMPLE_RATE,
            "replaysOnErrorSampleRate": settings.SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE,
            # Served by Caddy, which forwards it to Sentry (infra/systemd/Caddyfile.j2).
            "tunnel": "/_ci/envelope/",
        }
        sentry_trace = sentry_sdk.get_traceparent() or ""
        sentry_baggage = sentry_sdk.get_baggage() or ""

    build_sha = get_build_sha()
    return {
        "build_sha": build_sha,
        # Repository root at the commit this site runs, for links to the verification scripts and runbooks.
        "source_url": f"https://github.com/AlmaLinux/astra/blob/{build_sha or 'master'}/",
        "default_from_email_address": parseaddr(settings.DEFAULT_FROM_EMAIL)[1].strip(),
        "sentry_browser_bundle_src": sentry_browser_bundle_src,
        "sentry_browser_config": sentry_browser_config,
        "sentry_trace": sentry_trace,
        "sentry_baggage": sentry_baggage,
    }


def site_url_templates(_request) -> dict[str, object]:
    """URLs Vue links to from many pages, rendered once by base.html for shared/urlTemplates.ts."""
    return {
        "site_url_templates": {
            "user_profile": url_template("user-profile", username="username"),
            "organization_detail": url_template("organization-detail", organization_id="organization_id"),
            "organization_invoice": url_template(
                "organization-sponsorship-invoice", organization_id="organization_id", number="invoice_number"
            ),
            "membership_request_detail": url_template("membership-request-detail", pk="request_id"),
            "group_detail": url_template("group-detail", name="group_name"),
            "election_detail": url_template("election-detail", election_id="election_id"),
            "election_algorithm": url_template("election-algorithm-version", version="version"),
            "email_template_content": url_template("api-email-template-content", template_id="template_id"),
            "login": reverse("login"),
            "logo": static("core/images/almalinux-logo.svg"),
        },
    }


_MEMBERSHIP_NAV_URLS = frozenset({
    "membership-requests", "account-invitations", "account-invitations-upload",
    "membership-audit-log",
    "membership-stats", "membership-sponsors", "membership-minutes",
})

_MAIL_NAV_URLS = frozenset({
    "email-templates", "email-template-create", "email-template-edit",
    "send-mail", "email-images",
})


def sidebar_active_flags(request) -> dict[str, bool]:
    """Pre-compute sidebar section active flags to avoid repeating URL checks in base.html."""
    resolver_match = getattr(request, "resolver_match", None)
    url_name = resolver_match.url_name if resolver_match else ""
    return {
        # Other users' profiles share the URL name; only the viewer's own is "My Profile".
        "profile_nav_active": url_name == "user-profile"
        and normalize_freeipa_name(resolver_match.kwargs["username"]) == get_username(request),
        "membership_nav_active": url_name in _MEMBERSHIP_NAV_URLS,
        "mail_nav_active": url_name in _MAIL_NAV_URLS,
    }
