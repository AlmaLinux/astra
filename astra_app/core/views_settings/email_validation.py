import hashlib
import logging
import time
from collections.abc import Mapping
from typing import Final

import requests
from django.conf import settings
from django.contrib.sessions.backends.base import SessionBase
from django.core import signing
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET

from core.account_security import send_email_change_notice
from core.email_context import token_email_context, user_email_context
from core.ipa_user_attrs import _update_user_attrs
from core.logging_extras import exception_log_fields
from core.rate_limit import claim_once, count_untrusted_mail
from core.templated_email import queue_templated_email
from core.text import normalize_str
from core.tokens import make_settings_email_validation_token, read_settings_email_validation_token
from core.views_settings._helpers import _build_settings_route_config, _settings_user
from core.views_utils import (
    MSG_SERVICE_UNAVAILABLE,
    get_username,
    json_error,
    json_get_only,
    json_post_only,
)

logger = logging.getLogger(__name__)

# Session slot for the addresses waiting for their link, by attribute. Only the signed link carries an
# address otherwise, so Settings could not say that a change is under way.
_PENDING_EMAILS_SESSION_KEY: Final[str] = "_pending_emails"


def remember_pending_email(session: SessionBase, *, username: str, attr: str, address: str) -> None:
    """Note that a validation mail for `address` was queued; a newer one for the attribute replaces it."""
    session[_PENDING_EMAILS_SESSION_KEY] = {
        **session.get(_PENDING_EMAILS_SESSION_KEY, {}),
        attr: {"username": username, "address": address, "sent_at": time.time()},
    }


def forget_pending_email(session: SessionBase, attr: str) -> None:
    """Drop the address waiting for `attr`, which another change has overtaken."""
    pending = session.get(_PENDING_EMAILS_SESSION_KEY, {})
    if attr in pending:
        session[_PENDING_EMAILS_SESSION_KEY] = {key: entry for key, entry in pending.items() if key != attr}


def pending_emails(session: SessionBase, *, username: str, current: Mapping[str, object]) -> list[dict[str, str]]:
    """The addresses `username` is still waiting to confirm, given the `current` ones in FreeIPA.

    The link may be opened in another browser, which leaves this session untouched, so an address
    stops being pending by comparing it, and is then forgotten so that a later change cannot revive it.
    """
    pending = session.get(_PENDING_EMAILS_SESSION_KEY, {})
    waiting = {
        attr: entry
        for attr, entry in pending.items()
        if entry["username"] == username
        and time.time() - entry["sent_at"] <= settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS
        and entry["address"] != normalize_str(current.get(attr)).lower()
    }
    if waiting != pending:
        session[_PENDING_EMAILS_SESSION_KEY] = waiting
    return [{"attr": attr, "address": entry["address"]} for attr, entry in waiting.items()]


def _send_email_validation_email(
    *,
    username: str,
    name: str,
    attr: str,
    email_to_validate: str,
) -> None:
    base_ctx = user_email_context(username=username)
    queue_templated_email(
        recipients=[email_to_validate],
        sender=settings.DEFAULT_FROM_EMAIL,
        template_name=settings.EMAIL_VALIDATION_EMAIL_TEMPLATE_NAME,
        context={
            **base_ctx,
            "name": name or base_ctx["full_name"],
            "attr": attr,
            "email_to_validate": email_to_validate,
            **token_email_context(
                url_name="settings-email-validate",
                url_key="validate_url",
                token=make_settings_email_validation_token({"u": username, "a": attr, "v": email_to_validate}),
                ttl_seconds=settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS,
            ),
        },
        priority="high",
    )
    count_untrusted_mail()


def _load_settings_email_validation_state(request: HttpRequest, *, token_string: str) -> dict[str, str] | JsonResponse:
    """Check an email validation token for the viewer, or return the JSON error explaining why it can't be used."""
    username = get_username(request)
    if not token_string:
        return json_error("No token provided, please check your email validation link.", status=400)

    try:
        token = read_settings_email_validation_token(token_string)
    except signing.SignatureExpired:
        return json_error("This token is no longer valid, please request a new validation email.", status=400)
    except signing.BadSignature:
        return json_error("The token is invalid, please request a new validation email.", status=400)

    token_user = normalize_str(token.get("u"))
    attr = normalize_str(token.get("a"))
    value = normalize_str(token.get("v")).lower()

    if token_user != username:
        return json_error("This token does not belong to you.", status=403)

    if attr not in {"mail", "fasRHBZEmail"}:
        return json_error("The token is invalid, please request a validation email.", status=400)

    # Fail early when FreeIPA can't take the change anyway.
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu

    return {
        "username": username,
        "old_email": normalize_str(fu.email).lower(),
        "token_string": token_string,
        "attr": attr,
        "value": value,
    }


@require_GET
def settings_email_validate(request: HttpRequest) -> HttpResponse:
    """Email validation page shell; the Vue checks the link's `?token=` with settings_email_validate_detail_api."""
    return render(
        request,
        "core/settings_email_validation.html",
        {
            "settings_email_validation_detail_url": reverse("api-settings-email-validate-detail"),
            "settings_email_validation_submit_url": reverse("api-settings-email-validate"),
            "settings_email_validation_route_config": _build_settings_route_config(request),
        },
    )


@cache_control(private=True, no_cache=True)
@json_get_only
def settings_email_validate_detail_api(request: HttpRequest) -> JsonResponse:
    state = _load_settings_email_validation_state(request, token_string=normalize_str(request.GET.get("token")))
    if isinstance(state, JsonResponse):
        return state
    return JsonResponse({"email": state["value"], "email_type": "primary" if state["attr"] == "mail" else "bugzilla"})


@json_post_only
def settings_email_validate_api(request: HttpRequest) -> JsonResponse:
    state = _load_settings_email_validation_state(request, token_string=normalize_str(request.POST.get("token")))
    if isinstance(state, JsonResponse):
        return state

    username = state["username"]
    attr = state["attr"]
    value = state["value"]

    token_digest = hashlib.sha256(state["token_string"].encode("utf-8")).hexdigest()
    token_claim_key = f"astra:settings:email-validation-token-used:{token_digest}"
    if not claim_once(token_claim_key, ttl_seconds=settings.EMAIL_VALIDATION_TOKEN_TTL_SECONDS):
        logger.warning(
            "Email validation rejected: token already used username=%s attr=%s",
            username,
            attr,
        )
        return json_error("This validation link is no longer valid. Please request a new validation email.", status=400)

    try:
        if attr == "mail":
            _update_user_attrs(username, direct_updates={"o_mail": value})
        else:
            _update_user_attrs(username, setattrs=[f"fasRHBZEmail={value}"])
    except requests.exceptions.ConnectionError:
        return json_error(MSG_SERVICE_UNAVAILABLE, status=503)
    except Exception as error:
        logger.exception(
            "Email validation apply failed username=%s attr=%s",
            username,
            attr,
            extra=exception_log_fields(error),
        )
        if settings.DEBUG:
            return json_error(f"Failed to validate email (debug): {error}", status=500)
        return json_error("Failed to validate email due to an internal error.", status=500)

    send_email_change_notice(username=username, attr=attr, old=state["old_email"], new=value)
    return JsonResponse({"ok": True})
