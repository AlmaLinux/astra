import datetime
import logging
import re
from collections.abc import Mapping
from typing import Literal

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.email_context import token_email_context, user_email_context
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import normalize_freeipa_name
from core.logging_extras import auth_log_extra, current_exception_log_fields
from core.mail_backends import SEND_DESPITE_COMPLAINT_HEADER
from core.public_urls import build_public_absolute_url
from core.templated_email import queue_templated_email
from core.text import normalize_str
from core.tokens import make_browser_approval_token, make_password_reset_token

logger = logging.getLogger(__name__)

_DATETIME_MARKER_DICT_REPR_PATTERN = re.compile(
    r"""\{\s*(?P<key_quote>['\"])__datetime__(?P=key_quote)\s*:\s*(?P<value_quote>['\"])(?P<value>[^'\"]+)(?P=value_quote)\s*\}\s*"""
)


def normalize_last_password_change(value: object) -> str:
    """Return a stable string form for FreeIPA password-change timestamps."""
    if value is None:
        return ""

    if isinstance(value, dict):
        normalized_dict_dt = normalize_str(value.get("__datetime__"))
        if normalized_dict_dt:
            return normalized_dict_dt
        return normalize_str(value)

    normalized_value = normalize_str(value)
    if not normalized_value:
        return ""

    if "__datetime__" not in normalized_value or not normalized_value.startswith("{"):
        return normalized_value

    marker_match = _DATETIME_MARKER_DICT_REPR_PATTERN.fullmatch(normalized_value)
    if marker_match is not None:
        normalized_marker_value = normalize_str(marker_match.group("value"))
        if normalized_marker_value:
            return normalized_marker_value

    return normalized_value


def send_password_reset_email(
    *,
    username: str,
    email: str,
    last_password_change: str,
    invitation_token: str | None = None,
) -> None:
    canonical_last_password_change = normalize_last_password_change(last_password_change)

    token_payload: dict[str, str] = {
        "u": username,
        "e": email,
        "lpc": canonical_last_password_change,
    }
    normalized_invitation_token = normalize_str(invitation_token)
    if normalized_invitation_token:
        token_payload["i"] = normalized_invitation_token

    _queue_account_link_email(
        username=username,
        email=email,
        template_name=settings.PASSWORD_RESET_EMAIL_TEMPLATE_NAME,
        url_name="password-reset-confirm",
        url_key="reset_url",
        token=make_password_reset_token(token_payload),
    )


def send_browser_approval_email(*, username: str, email: str, last_password_change: str) -> None:
    _queue_account_link_email(
        username=username,
        email=email,
        template_name=settings.BROWSER_APPROVAL_EMAIL_TEMPLATE_NAME,
        url_name="browser-approval-confirm",
        url_key="approval_url",
        token=make_browser_approval_token(
            {"u": username, "e": email, "lpc": normalize_last_password_change(last_password_change)}
        ),
    )


def _queue_account_link_email(
    *,
    username: str,
    email: str,
    template_name: str,
    url_name: str,
    url_key: str,
    token: str,
) -> None:
    """Mail a signed link that gets the owner back into their account."""
    queue_templated_email(
        recipients=[email],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=template_name,
        context={
            **user_email_context(username=username, respect_privacy=False),
            **token_email_context(
                url_name=url_name,
                url_key=url_key,
                token=token,
                ttl_seconds=settings.PASSWORD_RESET_TOKEN_TTL_SECONDS,
            ),
        },
        priority="high",
        # Whoever marked one of our mails as spam (perhaps a flood a stranger requested) must not
        # lose the way back into their account. A bounced address still gets nothing.
        headers={SEND_DESPITE_COMPLAINT_HEADER: "1"},
        # A mail that waited out an outage is worthless once its link has expired.
        expires_at=timezone.now() + datetime.timedelta(seconds=settings.PASSWORD_RESET_TOKEN_TTL_SECONDS),
    )


def account_link_mismatch(token: Mapping[str, object], user: FreeIPAUser) -> Literal["email", "password"] | None:
    """What changed on the account since a mailed link was signed, if that voids the link."""
    token_email = normalize_str(token.get("e")).lower()
    user_email = normalize_str(user.email).lower()
    if token_email and user_email and token_email != user_email:
        return "email"
    if normalize_last_password_change(token.get("lpc")) != normalize_last_password_change(user.last_password_change):
        return "password"
    return None


def send_password_reset_success_email(*, username: str, email: str) -> None:
    queue_templated_email(
        recipients=[email],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=settings.PASSWORD_RESET_SUCCESS_EMAIL_TEMPLATE_NAME,
        context={
            **user_email_context(username=username, respect_privacy=False),
            "login_url": build_public_absolute_url(reverse("login")),
        },
    )


def find_user_for_password_reset(identifier: str) -> FreeIPAUser | None:
    """The account an emailed reset may act on, or None.

    The request, confirm and OTP-retry paths all come through here, so refusing an account here
    also kills links issued before it became ineligible. Admins and the filtered (service) accounts
    recover through another admin: control of one mailbox must not be enough to take them over.
    """
    user = _lookup_user_for_password_reset(identifier)
    if user is None:
        return None
    if user.is_superuser or normalize_freeipa_name(user.username) in settings.FREEIPA_FILTERED_USERNAMES:
        logger.info(
            "Password reset refused for ineligible account username=%s",
            user.username,
            extra=auth_log_extra(
                event="astra.auth.password_reset.ineligible_account",
                outcome="refused",
                username=user.username,
            ),
        )
        return None
    return user


def _lookup_user_for_password_reset(identifier: str) -> FreeIPAUser | None:
    value = normalize_str(identifier)
    if not value:
        logger.debug("Password reset lookup skipped: empty identifier")
        return None

    if "@" in value:
        logger.debug(
            "Password reset lookup attempt identifier_type=email identifier=%s",
            value,
        )
        try:
            user = FreeIPAUser.find_by_email(value)
            if user is None:
                logger.debug(
                    "Password reset lookup result identifier_type=email identifier=%s result=not_found",
                    value,
                )
                return None

            # Canonicalize through username lookup so request-time lpc matches
            # the confirm-time source used by password_reset_confirm_api().
            username = normalize_str(user.username)
            resolved_email = normalize_str(user.email).lower()
            logger.debug(
                "Password reset lookup email result identifier=%s resolved_username=%s resolved_email=%s",
                value,
                username,
                resolved_email,
            )
            if not username:
                logger.warning(
                    "Password reset lookup canonicalization failed "
                    "identifier_type=email identifier=%s reason=missing_username",
                    value,
                )
                return None

            # Anonymous request: without this a private user's email would be redacted and the reset mail unsendable.
            canonical_user = FreeIPAUser.get(username, respect_privacy=False)
            if canonical_user is None:
                logger.warning(
                    "Password reset lookup canonicalization failed "
                    "identifier_type=email identifier=%s resolved_username=%s reason=canonical_user_missing",
                    value,
                    username,
                )
                return None

            canonical_username = normalize_str(canonical_user.username)
            canonical_email = normalize_str(canonical_user.email).lower()
            logger.debug(
                "Password reset lookup success identifier_type=email identifier=%s "
                "resolved_username=%s resolved_email=%s canonical_username=%s canonical_email=%s",
                value,
                username,
                resolved_email,
                canonical_username,
                canonical_email,
            )
            return canonical_user
        except Exception:
            logger.exception(
                "Password reset lookup by email failed identifier=%s",
                value,
                extra=current_exception_log_fields(),
            )
            return None

    logger.debug(
        "Password reset lookup attempt identifier_type=username identifier=%s",
        value,
    )
    try:
        user = FreeIPAUser.get(value, respect_privacy=False)
        if user is None:
            logger.debug(
                "Password reset lookup result identifier_type=username identifier=%s result=not_found",
                value,
            )
            return None

        resolved_username = normalize_str(user.username)
        resolved_email = normalize_str(user.email).lower()
        logger.debug(
            "Password reset lookup success identifier_type=username identifier=%s "
            "resolved_username=%s resolved_email=%s",
            value,
            resolved_username,
            resolved_email,
        )
        return user
    except Exception:
        logger.exception(
            "Password reset lookup by username failed identifier=%s",
            value,
            extra=current_exception_log_fields(),
        )
        return None
