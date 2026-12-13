"""Shared view utilities: authentication helpers, CoC enforcement, JSON API plumbing.

FreeIPA attribute manipulation helpers live in ``core.ipa_user_attrs``.
"""

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import wraps
from typing import Literal
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

from core.agreements import get_agreement_for_user, has_enabled_agreements
from core.country_codes import country_code_status_from_user_data
from core.logging_extras import current_exception_log_fields
from core.settings_tabs import (
    SETTINGS_TAB_REGISTRY,
    get_settings_tabs,
    is_settings_tab,
    normalize_settings_tab,
)

logger = logging.getLogger(__name__)

_SETTINGS_HIGHLIGHTS: frozenset[str] = frozenset({"country_code"})


def send_mail_url(
    *,
    to_type: str,
    to: str,
    template_name: str,
    extra_context: dict[str, str],
    action_status: str = "",
    reply_to: str | None = None,
    cc: str | None = None,
    attachment_tokens: Sequence[str] = (),
) -> str:
    """Build a deep-link URL for the send-mail view.

    Args:
        to_type: Recipient mode for send-mail (for example ``"users"``,
            ``"group"``, ``"manual"``, or ``"csv"``).
        to: Recipient identifier for the selected mode. For ``"csv"`` this
            is typically an empty string because recipients come from session
            CSV data.
        template_name: Email template identifier to preselect.
        extra_context: Additional query parameters that become template
            variables in the send-mail flow.
        action_status: Optional action state marker (for example
            ``"approved"``).
        reply_to: Optional reply-to address list (comma-separated when
            multiple values are needed).
        cc: Optional CC address list (comma-separated).
        attachment_tokens: Signed references (``MailAttachment.to_token()``)
            to files to pre-attach.

    Returns:
        Absolute path for ``send-mail`` including URL-encoded query params.

    Examples:
        send_mail_url(
            to_type="manual",
            to="user@example.com",
            template_name="org_claim",
            extra_context={"organization_name": "Example Org"},
            reply_to="committee@example.com",
        )
        send_mail_url(
            to_type="csv",
            to="",
            template_name="election_voting_credentials",
            extra_context={"election_committee_email": "vote@example.com"},
        )
    """
    query_params = {
        "type": to_type,
        "to": to,
        "template": template_name,
        **extra_context,
    }
    if reply_to:
        query_params["reply_to"] = reply_to
    if action_status:
        query_params["action_status"] = action_status
    if cc:
        query_params["cc"] = cc
    if attachment_tokens:
        query_params["attachment"] = list(attachment_tokens)
    send_mail_path = reverse("send-mail")
    return f"{send_mail_path}?{urlencode(query_params, doseq=True)}"


def url_template(route: str, *, fixed: Mapping[str, object] | None = None, **placeholders: str) -> str:
    """A route's URL with `__name__` placeholders for the Vue to fill in (shared/urlTemplates.ts).

    Each keyword maps a URL parameter to its placeholder name, so
    ``url_template("membership-request-detail", pk="request_id")`` is "/membership/request/__request_id__/".
    ``fixed`` gives the remaining URL parameters their real values.
    """
    # Digits pass every path converter (int and str alike); each is swapped for its placeholder afterwards.
    sentinels = {name: str(987654321 + index) for index, name in enumerate(placeholders)}
    url = reverse(route, kwargs={**(fixed or {}), **sentinels})
    for name, placeholder in placeholders.items():
        url = url.replace(sentinels[name], f"__{placeholder}__")
    return url


def json_error(message: str, *, status: int) -> JsonResponse:
    """The /api/v1/ failure body that is not a form validation error (see form_errors_response)."""
    return JsonResponse({"ok": False, "error": message}, status=status)


def json_methods_only[**P](*methods: str) -> Callable[[Callable[P, HttpResponse]], Callable[P, HttpResponse]]:
    """Answer other methods to a JSON endpoint with a JSON 405.

    Django's require_GET/require_POST reply with an empty HTML 405, which shared/http.ts can't read.
    """

    def decorator(view_func: Callable[P, HttpResponse]) -> Callable[P, HttpResponse]:
        @wraps(view_func)
        def _wrapped(*args: P.args, **kwargs: P.kwargs) -> HttpResponse:
            request = args[0]
            if not isinstance(request, HttpRequest) or request.method not in methods:
                response = json_error("Method not allowed.", status=405)
                response["Allow"] = ", ".join(methods)
                return response
            return view_func(*args, **kwargs)

        return _wrapped

    return decorator


json_get_only = json_methods_only("GET")
json_post_only = json_methods_only("POST")


def request_data(request: HttpRequest) -> Mapping[str, object]:
    """The submitted fields of a JSON or form-encoded request body.

    A body that is not a JSON object reads as empty, so the endpoint's own
    validation reports what is missing instead of each caller handling bad JSON.
    """
    if not (request.content_type or "").startswith("application/json"):
        return request.POST
    try:
        data = json.loads(request.body or b"{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def normalize_freeipa_name(value: object) -> str:
    """Canonical form of a FreeIPA user or group name: FreeIPA stores both lowercased."""
    return str(value or "").strip().lower()


def try_get_username_from_user(user: object) -> str:
    """Best-effort username extraction for user-like objects.

    This is used in template tags and utility code that may receive
    FreeIPA users, Django users, or test doubles.
    """
    if user is None:
        return ""

    username: str | None = None
    if hasattr(user, "username"):
        try:
            username_obj = user.username
        except Exception:
            username_obj = ""
        username = normalize_freeipa_name(username_obj)
        if username:
            return username

    if hasattr(user, "get_username"):
        try:
            username_func = user.get_username
        except Exception:
            username_func = None
        if callable(username_func):
            try:
                username = normalize_freeipa_name(username_func())
            except Exception:
                username = ""
            if username:
                return username

    return ""


def get_username(request: HttpRequest, *, allow_user_fallback: bool = True) -> str:
    """Extract the authenticated username from session (authoritative) or user object.

    The FreeIPA auth backend stores the canonical username in the session
    at login time. This is the most reliable source since the Django user
    object may be loaded from cache with a different casing or format.
    """
    session = request.session if hasattr(request, "session") else None
    username = normalize_freeipa_name(session.get("_freeipa_username") if session else None)
    if username or not allow_user_fallback:
        return username
    return try_get_username_from_user(request.user)


MSG_SERVICE_UNAVAILABLE = (
    "This action cannot be completed right now because AlmaLinux Accounts is temporarily unavailable. "
    "Please try again later."
)


def settings_context(active_tab: str, *, show_agreements_tab: bool | None = None) -> dict[str, object]:
    if show_agreements_tab is None:
        try:
            show_agreements_tab = has_enabled_agreements()
        except Exception:
            # Dedicated settings sub-pages should still render even if FreeIPA-backed
            # agreement discovery is temporarily unavailable.
            show_agreements_tab = False

    visible_tabs = list(get_settings_tabs(show_agreements_tab=show_agreements_tab))
    return {
        "active_tab": normalize_settings_tab(active_tab, show_agreements_tab=show_agreements_tab),
        "show_agreements_tab": show_agreements_tab,
        "tabs": [tab.tab_id for tab in SETTINGS_TAB_REGISTRY],
        "settings_tabs": visible_tabs,
    }


def settings_url(
    *,
    tab: str | None = None,
    agreement: str | None = None,
    highlight: str | None = None,
    return_to: str | None = None,
) -> str:
    """Build canonical settings URL with allowlisted query parameters."""

    params: dict[str, str] = {}

    if tab and is_settings_tab(tab):
        params["tab"] = tab

    if agreement:
        params["agreement"] = agreement

    if highlight in _SETTINGS_HIGHLIGHTS:
        params["highlight"] = highlight

    # Only allow safe relative paths or the legacy `profile` value.
    if return_to == "profile" or (return_to and return_to.startswith("/") and not return_to.startswith("//")):
        params["return"] = return_to

    base = reverse("settings")
    if not params:
        return base
    return f"{base}?{urlencode(params)}"


def agreement_settings_url(agreement_cn: str | None, *, return_to: str | None = None) -> str:
    """Return the canonical settings deep-link for agreement signing."""
    return settings_url(tab="agreements", agreement=agreement_cn, return_to=return_to)


def chat_link_bootstrap_context() -> dict[str, str]:
    return {
        "chat_irc_default_server": settings.CHAT_NETWORKS["irc"]["default_server"],
        "chat_matrix_default_server": settings.CHAT_NETWORKS["matrix"]["default_server"],
        "chat_mattermost_default_server": settings.CHAT_NETWORKS["mattermost"]["default_server"],
        "chat_mattermost_default_team": settings.CHAT_NETWORKS["mattermost"]["default_team"],
        "chat_matrix_to_args": settings.CHAT_MATRIX_TO_ARGS,
    }


def country_code_required_message(action_label: str) -> str:
    return f"A valid country code is required before you can {action_label}. Please set it on the Profile tab."


@dataclass(frozen=True, slots=True)
class BlockedAction:
    """A precondition the user must meet before an action: why, and where they can fix it.

    APIs report `reason` in their JSON error; page views use `page_response()`.
    """

    reason: str
    fix_url: str

    def page_response(self, request: HttpRequest) -> HttpResponse:
        messages.error(request, self.reason)
        return redirect(self.fix_url)


def block_action_without_country_code(
    request: HttpRequest,
    *,
    user_data: dict | None,
    action_label: str,
) -> BlockedAction | None:
    """Enforce that a user has a valid country code before performing an action.

    This is a legal/compliance requirement used across multiple flows (e.g.
    settings updates, membership requests).
    """

    status = country_code_status_from_user_data(user_data)
    if status.is_valid:
        return None

    return BlockedAction(
        reason=country_code_required_message(action_label),
        fix_url=settings_url(tab="profile", highlight="country_code", return_to=request.get_full_path()),
    )


def has_signed_coc(username: str) -> bool:
    username = username.strip()
    if not username:
        return False
    agreement_cn = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN
    if not agreement_cn:
        return False
    try:
        agreement = get_agreement_for_user(username, agreement_cn)
    except Exception:
        logger.exception("Failed to load Code of Conduct agreement", extra=current_exception_log_fields())
        return False
    if agreement is None:
        return False
    return bool(agreement.signed)


def block_action_without_coc(
    request: HttpRequest,
    *,
    username: str,
    action_label: str,
) -> BlockedAction | None:
    """Enforce signing the Community Code of Conduct before actions."""

    if has_signed_coc(username):
        return None

    agreement_cn = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN
    label = agreement_cn or "Community Code of Conduct"
    return BlockedAction(
        reason=f"You must sign the {label} before you can {action_label}.",
        fix_url=agreement_settings_url(agreement_cn, return_to=request.get_full_path()),
    )


def _normalize_str(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def typed_confirmation_matches(typed: object, expected: str) -> bool:
    """Whether a "type the name to confirm" value matches, ignoring case and surrounding spaces.

    Destructive actions check this server-side too: the disabled button is only a convenience.
    """
    expected = _normalize_str(expected)
    return bool(expected) and _normalize_str(typed).casefold() == expected.casefold()


_DATATABLES_BASE_ALLOWED_PARAMS: frozenset[str] = frozenset(
    {
        "draw",
        "start",
        "length",
        "search[value]",
        "search[regex]",
        "order[0][column]",
        "order[0][dir]",
        "order[0][name]",
        "columns[0][data]",
        "columns[0][name]",
        "columns[0][searchable]",
        "columns[0][orderable]",
        "columns[0][search][value]",
        "columns[0][search][regex]",
    }
)


@dataclass(frozen=True)
class DataTablesOrder:
    """The one ordering a server-side DataTables endpoint accepts: its first column, sorted one way.

    With ``name`` set, ``order[0][name]`` and ``columns[0][name]`` must match it too.
    """

    data: str
    direction: Literal["asc", "desc"]
    name: str | None = None


def parse_datatables_request_base(
    request: HttpRequest,
    *,
    additional_allowed_params: set[str] | frozenset[str] | None = None,
    allow_cache_buster: bool,
    expected_order: DataTablesOrder | None = None,
) -> tuple[int, int, int]:
    """Validate a DataTables query strictly and return ``(draw, start, length)``.

    Raises ValueError on anything the endpoint does not support: unknown params,
    client-side search, or an ordering other than ``expected_order``.
    """
    allowed_params = _DATATABLES_BASE_ALLOWED_PARAMS | (additional_allowed_params or frozenset())

    for key in request.GET.keys():
        if key == "_" and allow_cache_buster:
            cache_buster = _normalize_str(request.GET.get(key))
            if not cache_buster.isdigit():
                raise ValueError("Invalid query parameters.")
            continue
        if key not in allowed_params:
            raise ValueError("Invalid query parameters.")

    try:
        draw = int(str(request.GET.get("draw") or ""))
        start = int(str(request.GET.get("start") or ""))
        length = int(str(request.GET.get("length") or ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid query parameters.") from exc

    if draw < 0 or start < 0:
        raise ValueError("Invalid query parameters.")
    if length <= 0 or length > 100:
        raise ValueError("Invalid query parameters.")
    if expected_order is not None:
        order = (
            _normalize_str(request.GET.get("order[0][column]")),
            _normalize_str(request.GET.get("order[0][dir]")).lower(),
            _normalize_str(request.GET.get("columns[0][data]")),
            _normalize_str(request.GET.get("columns[0][searchable]")).lower(),
            _normalize_str(request.GET.get("columns[0][orderable]")).lower(),
        )
        if order != ("0", expected_order.direction, expected_order.data, "true", "true"):
            raise ValueError("Invalid query parameters.")
        if expected_order.name is not None and (
            _normalize_str(request.GET.get("order[0][name]")) != expected_order.name
            or _normalize_str(request.GET.get("columns[0][name]")) != expected_order.name
        ):
            raise ValueError("Invalid query parameters.")
    if _normalize_str(request.GET.get("search[regex]")).lower() == "true":
        raise ValueError("Invalid query parameters.")
    if _normalize_str(request.GET.get("columns[0][search][regex]")).lower() == "true":
        raise ValueError("Invalid query parameters.")
    if _normalize_str(request.GET.get("columns[0][search][value]")).strip():
        raise ValueError("Invalid query parameters.")
    if _normalize_str(request.GET.get("search[value]")).strip():
        raise ValueError("Invalid query parameters.")

    return draw, start, length


def datatables_payload(*, draw: int, records_total: int, records_filtered: int, data: list[object]) -> dict[str, object]:
    """The DataTables server-side response envelope, with the API's snake_case keys."""
    return {"draw": draw, "records_total": records_total, "records_filtered": records_filtered, "data": data}
