import logging
from functools import partial
from typing import Final

from django import forms
from django.conf import settings
from django.contrib.auth.models import User
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET

from core.account_deletion import get_account_deletion_blockers
from core.agreements import (
    AgreementForUser,
    fas_group_cns,
    has_enabled_agreements,
    list_agreements_for_user,
    missing_group_agreements,
    render_agreement_markdown,
)
from core.auth_throttle import emit_rate_limit_denial_log
from core.form_payloads import TEXT_INPUT_ATTRS, form_field_payload, form_payload
from core.forms_selfservice import (
    AccountDeletionRequestForm,
    EmailsForm,
    KeysForm,
    MembershipTerminationForm,
    OTPAddForm,
    OTPConfirmForm,
    OTPTokenActionForm,
    PasswordChangeFreeIPAForm,
    PrivacySettingsForm,
    ProfileForm,
    SocialsForm,
)
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import first_attr_ci
from core.ipa_utils import bool_from_ipa
from core.membership import get_valid_memberships
from core.models import PRIVACY_REASON_RETENTION_DAYS, MembershipLog
from core.rate_limit import allow_request
from core.settings_tabs import is_settings_tab
from core.text import normalize_str
from core.views_settings._helpers import (
    _active_account_deletion_request,
    _build_settings_route_config,
    _settings_user,
)
from core.views_settings.avatar import _avatar_provider_code, _detect_avatar_provider
from core.views_settings.email_validation import pending_emails
from core.views_settings.profile import (
    _country_attr,
    _emails_initial,
    _is_private,
    _keys_initial,
    _profile_initial,
    _socials_initial,
)
from core.views_utils import get_username, json_error, json_get_only, settings_context

logger = logging.getLogger(__name__)


_SETTINGS_ALLOWED_WIDGET_ATTRS: Final[frozenset[str]] = TEXT_INPUT_ATTRS | {
    "accept",
    "class",
    "list",
    "multiple",
    "readonly",
    "rows",
    "step",
}


def _serialize_settings_form(*, form: forms.Form) -> dict[str, object]:
    return form_payload(form, partial(form_field_payload, allowed_attrs=_SETTINGS_ALLOWED_WIDGET_ATTRS))


def _requested_settings_view(request: HttpRequest) -> tuple[str, str, str | None]:
    """Return the (tab, highlight, agreement cn) a settings GET asks for, falling back to safe defaults."""
    requested_tab = normalize_str(request.GET.get("tab")) or "profile"
    if not is_settings_tab(requested_tab):
        requested_tab = "profile"
    highlight = normalize_str(request.GET.get("highlight"))
    if highlight != "country_code":
        highlight = ""
    return requested_tab, highlight, normalize_str(request.GET.get("agreement")) or None


def _build_settings_payload(request: HttpRequest, *, fu: FreeIPAUser) -> dict[str, object]:
    """The settings page data for the tab/highlight/agreement the request asks for; Http404 for an unknown agreement."""
    requested_tab, highlight, agreement_cn = _requested_settings_view(request)
    data = fu._user_data
    username = get_username(request)

    email_is_blacklisted = False
    current_email = normalize_str(first_attr_ci(data, "mail", ""))
    if current_email:
        try:
            from django_ses.models import BlacklistedEmail

            email_is_blacklisted = BlacklistedEmail.objects.filter(email__iexact=current_email).exists()
        except ImportError:
            pass

    try:
        raw_otp_tokens = FreeIPAUser.otp_tokens(username)
    except Exception:  # noqa: BLE001  logged; the other settings tabs stay usable
        # The rest of the settings stay usable; the security tab then lists no tokens.
        logger.warning("Settings: OTP token lookup failed username=%s", username, exc_info=True)
        raw_otp_tokens = []
    otp_tokens = sorted(
        (
            {
                "description": normalize_str(first_attr_ci(token, "description", "")),
                "unique_id": normalize_str(first_attr_ci(token, "ipatokenuniqueid", "")),
                "disabled": bool_from_ipa(token.get("ipatokendisabled")),
            }
            for token in raw_otp_tokens
        ),
        key=lambda token: token["description"].casefold(),
    )

    agreement: AgreementForUser | None = None
    agreements = []
    required_agreements: dict[str, set[str]] = {}
    fas_group_keys: set[str] = set()

    try:
        show_agreements_tab = has_enabled_agreements()
    except Exception:  # noqa: BLE001  logged; the page renders without the agreements tab
        logger.warning("Settings: agreements check failed username=%s", username, exc_info=True)
        show_agreements_tab = False

    if show_agreements_tab:
        user_groups = fu.groups_list
        try:
            agreements = list_agreements_for_user(
                username,
                user_groups=user_groups,
                include_disabled=False,
                applicable_only=False,
            )
            required_agreements = missing_group_agreements(agreements, user_groups=user_groups)
            if any(item.groups for item in agreements):
                fas_group_keys = {cn.lower() for cn in fas_group_cns()}
            if agreement_cn:
                agreement_key = agreement_cn.lower()
                agreement = next((item for item in agreements if item.cn.lower() == agreement_key), None)
                if agreement is None:
                    raise Http404("Agreement not found")
        except Http404:
            raise
        except Exception:  # noqa: BLE001  logged; the page renders without the agreements tab
            logger.warning("Settings: agreements lookup failed username=%s", username, exc_info=True)
            show_agreements_tab = False
            agreements = []
            agreement = None

    tabs = settings_context(requested_tab, show_agreements_tab=show_agreements_tab)
    profile_form = ProfileForm(initial=_profile_initial(data, country_attr=_country_attr()))
    active_deletion_request = _active_account_deletion_request(username)
    _privacy_blocker_codes, privacy_warnings = get_account_deletion_blockers(username)
    avatar_provider_path, avatar_url = _detect_avatar_provider(request.user, size=96)

    payload: dict[str, object] = {
        "active_tab": tabs["active_tab"],
        "tabs": [tab.tab_id for tab in tabs["settings_tabs"]],
        "profile": {
            "form": _serialize_settings_form(form=profile_form),
            "avatar_url": avatar_url,
            "avatar_provider": _avatar_provider_code(avatar_provider_path),
            # A private user's identicon is forced by username, so a photo uploaded at the provider never shows.
            "avatar_is_private": _is_private(data),
            "highlight": highlight,
            "username": username,
            "full_name": fu.full_name,
        },
        "emails": {
            "form": _serialize_settings_form(form=EmailsForm(initial=_emails_initial(data))),
            "email_is_blacklisted": email_is_blacklisted,
            "pending": pending_emails(request.session, username=username, current=_emails_initial(data)),
        },
        "socials": {
            "form": _serialize_settings_form(form=SocialsForm(initial=_socials_initial(data))),
            "chat_defaults": {
                "mattermost_server": settings.CHAT_NETWORKS["mattermost"]["default_server"],
                "mattermost_team": settings.CHAT_NETWORKS["mattermost"]["default_team"],
                "irc_server": settings.CHAT_NETWORKS["irc"]["default_server"],
                "matrix_server": settings.CHAT_NETWORKS["matrix"]["default_server"],
            },
        },
        "keys": {"form": _serialize_settings_form(form=KeysForm(initial=_keys_initial(data)))},
        "security": {
            "using_otp": bool(otp_tokens),
            "password": {"form": _serialize_settings_form(form=PasswordChangeFreeIPAForm(password_user=User(username=username)))},
            "otp_add": {"form": _serialize_settings_form(form=OTPAddForm(prefix="add"))},
            "otp_confirm": {"form": _serialize_settings_form(form=OTPConfirmForm(prefix="confirm"))},
            # Its own ids, as its fields are named like the password card's and a prefix would rename them.
            "otp_token_action": {
                "form": _serialize_settings_form(form=OTPTokenActionForm(auto_id="id_token_action_%s"))
            },
            "otp_tokens": otp_tokens,
        },
        "privacy": {
            "form": _serialize_settings_form(form=PrivacySettingsForm(initial={"fasIsPrivate": _is_private(data)})),
            "account_deletion_form": None
            if active_deletion_request is not None
            else _serialize_settings_form(form=AccountDeletionRequestForm(auto_id="id_deletion_%s")),
            "active_deletion_request": None
            if active_deletion_request is None
            else {"status": active_deletion_request.status},
            "privacy_warnings": [str(warning) for warning in privacy_warnings],
            "reason_retention_days": PRIVACY_REASON_RETENTION_DAYS,
        },
        "membership": {
            "reason_retention_days": PRIVACY_REASON_RETENTION_DAYS,
            "active_memberships": [
                {
                    "membership_type_code": membership.membership_type.code,
                    "membership_type_name": membership.membership_type.name,
                    "created_at": membership.created_at.isoformat(),
                    "expires_at": membership.expires_at.isoformat(),
                    "termination_form": _serialize_settings_form(
                        form=MembershipTerminationForm(auto_id=f"id_membership_{membership.membership_type.code}_%s")
                    ),
                }
                for membership in get_valid_memberships(username=username)
            ],
            "history": [
                {
                    "membership_type_name": entry.membership_type.name,
                    "created_at": entry.created_at.isoformat(),
                    "action": entry.action,
                    "ended_by_member": entry.action == MembershipLog.Action.terminated and entry.actor_username == username,
                    "has_request": entry.membership_request_id is not None,
                }
                for entry in MembershipLog.objects.filter(target_username=username)
                # How the committee handles its queue is not the member's history.
                .exclude(action__in=[MembershipLog.Action.ignored, MembershipLog.Action.reopened])
                .select_related("membership_type")
                .order_by("-created_at", "-pk")[:25]
            ],
        },
    }
    if show_agreements_tab:

        def agreement_payload(item: AgreementForUser) -> dict[str, object]:
            return {
                "cn": item.cn,
                "groups": list(item.groups),
                "fas_groups": [cn for cn in item.groups if cn.lower() in fas_group_keys],
                "signed": bool(item.signed),
                # Everyone needs the Code of Conduct, whatever their groups, as on My Profile.
                "required": item.cn in required_agreements
                or (not item.signed and item.cn == settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN),
            }

        payload["agreements"] = {
            "agreement": None
            if agreement is None
            else agreement_payload(agreement)
            | {"description_html": render_agreement_markdown(agreement.description)},
            "agreements": [agreement_payload(item) for item in agreements],
        }
    return payload


@require_GET
def settings_root(request: HttpRequest) -> HttpResponse:
    """Unified settings page shell; the Vue loads the `?tab=` it was opened with from settings_detail_api."""
    return render(
        request,
        "core/settings_shell.html",
        {
            "settings_api_url": reverse("api-settings-detail"),
            "settings_route_config": _build_settings_route_config(request),
        },
    )


@cache_control(private=True, no_cache=True)
@json_get_only
def settings_detail_api(request: HttpRequest) -> HttpResponse:
    # Charged first: the payload costs an uncached FreeIPA call and an object storage one.
    username = get_username(request)
    limit = settings.SETTINGS_VIEW_RATE_LIMIT_LIMIT
    window_seconds = settings.SETTINGS_VIEW_RATE_LIMIT_WINDOW_SECONDS
    if not allow_request(scope="settings.view", key_parts=[username], limit=limit, window_seconds=window_seconds):
        emit_rate_limit_denial_log(
            request, endpoint="settings-detail", limit=limit, window_seconds=window_seconds, subject=username
        )
        return json_error("Too many requests. Please wait a moment and try again.", status=429)
    fu = _settings_user(request)
    if isinstance(fu, JsonResponse):
        return fu
    try:
        return JsonResponse(_build_settings_payload(request, fu=fu))
    except Http404:
        return json_error("Agreement not found.", status=404)
