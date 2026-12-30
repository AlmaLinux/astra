"""Shared view utilities: authentication helpers, CoC enforcement, JSON API plumbing.

FreeIPA attribute manipulation helpers live in ``core.ipa_user_attrs``.
"""

import json
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.db import connection, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.agreements import get_agreement_for_user, has_enabled_agreements
from core.country_codes import country_code_status_from_user_data
from core.freeipa.utils import normalize_freeipa_name
from core.settings_tabs import (
    SETTINGS_TAB_REGISTRY,
    get_settings_tabs,
    is_settings_tab,
    normalize_settings_tab,
)
from core.text import normalize_str

logger = logging.getLogger(__name__)


@contextmanager
def advisory_xact_lock(key: str, *, wait: bool = True) -> Iterator[bool]:
    """Run the block in a transaction holding a PostgreSQL advisory lock named `key`.

    One holder per key at a time, so a check and the write it guards cannot interleave.
    The lock is released when the transaction ends.

    Yields whether the lock is held. That is always true with `wait`; without it, a block that
    finds the lock taken gets False at once and must not do the guarded work.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        if wait:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [key])
            yield True
        else:
            cursor.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", [key])
            yield cursor.fetchone()[0]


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


class RequestThrottled(Exception):
    """Raised from deep inside a view when a client's budget is spent; `ApiJsonErrorMiddleware` answers 429."""


def moves_on(request: HttpRequest) -> bool:
    """Whether the caller leaves its page afterwards, so the next page has to say what was done.

    Such a caller posts `announce`; one that stays says it itself.
    """
    return request.POST.get("announce") == "1"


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


def json_anonymous_only[**P](view_func: Callable[P, HttpResponse]) -> Callable[P, HttpResponse]:
    """Refuse a signed-in visitor: the anonymous auth flows (reset, registration) only exist before login."""

    @wraps(view_func)
    def _wrapped(*args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        request = args[0]
        if isinstance(request, HttpRequest) and request.user.is_authenticated:
            return json_error("You are already signed in.", status=403)
        return view_func(*args, **kwargs)

    return _wrapped


def anonymous_shell_view(template_name: str) -> Callable[[HttpRequest], HttpResponse]:
    """A GET-only Vue shell page for an anonymous flow; the page fetches its data from its /api/v1 endpoint."""

    @require_safe
    def view(request: HttpRequest) -> HttpResponse:
        if request.user.is_authenticated:
            return redirect("home")
        return render(request, template_name)

    return view


def request_data(request: HttpRequest) -> Mapping[str, object]:
    """The submitted fields of a JSON or form-encoded request body.

    A body that is not a JSON object reads as empty, so the endpoint's own
    validation reports what is missing instead of each caller handling bad JSON.
    """
    if not (request.content_type or "").startswith("application/json"):
        return request.POST
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, RecursionError):
        # ValueError covers bad UTF-8, bad JSON and integers past Python's digit limit.
        # RecursionError: nesting deeper than the parser allows, which fits well under the body cap.
        return {}
    return data if isinstance(data, dict) else {}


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
        except Exception:  # noqa: BLE001  best-effort lookup on duck-typed users (template tags, test doubles)
            username_obj = ""
        username = normalize_freeipa_name(username_obj)
        if username:
            return username

    if hasattr(user, "get_username"):
        try:
            username_func = user.get_username
        except Exception:  # noqa: BLE001  best-effort lookup on duck-typed users
            username_func = None
        if callable(username_func):
            try:
                username = normalize_freeipa_name(username_func())
            except Exception:  # noqa: BLE001  best-effort lookup on duck-typed users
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
        except Exception:  # noqa: BLE001  settings sub-pages still render while agreement discovery is unavailable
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
    return f"Tell us which country you live in before you can {action_label}. Please set it on the Profile tab."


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
    # An outage propagates to FreeIPAUnavailableMiddleware (503) instead of reading as "not signed".
    agreement = get_agreement_for_user(username, agreement_cn)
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


def typed_confirmation_matches(typed: object, expected: str) -> bool:
    """Whether a "type the name to confirm" value matches, ignoring case and surrounding spaces.

    Destructive actions check this server-side too: the disabled button is only a convenience.
    """
    expected = normalize_str(expected)
    return bool(expected) and normalize_str(typed).casefold() == expected.casefold()


MAX_PAGE_SIZE = 100


def parse_page_request(
    request: HttpRequest,
    *,
    additional_allowed_params: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, int]:
    """Validate a table list query strictly and return ``(page, page_size)``.

    ``page`` stays a string for ``api_pagination.paginate``, which clamps it into range.
    Raises ValueError on an unknown param, a bad page or a ``page_size`` outside 1..100.
    """
    if not request.GET.keys() <= {"page", "page_size"} | additional_allowed_params:
        raise ValueError("Invalid query parameters.")

    page = request.GET.get("page", "1")
    page_size = request.GET.get("page_size", "")
    if not (page.isascii() and page.isdecimal() and page_size.isascii() and page_size.isdecimal()):
        raise ValueError("Invalid query parameters.")
    if int(page) < 1 or not 1 <= int(page_size) <= MAX_PAGE_SIZE:
        raise ValueError("Invalid query parameters.")
    return page, int(page_size)
