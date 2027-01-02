import logging
from typing import cast
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.agreements import has_enabled_agreements, list_agreements_for_user, missing_group_agreements
from core.api_pagination import paginate
from core.avatar_providers import resolve_avatar_urls_for_users
from core.country_codes import country_code_status_from_user_data
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import first_attr_ci, get_attr_ci, normalize_freeipa_name
from core.freeipa_directory import normalize_user_search_query, snapshot_freeipa_users, user_matches_search_query
from core.ipa_user_attrs import _value_to_text, split_list_field
from core.membership import MembershipPanelEntry, get_valid_memberships_by_organization_ids, membership_panel
from core.membership_dues import request_dues_payloads
from core.membership_payloads import (
    membership_action_url_templates,
    membership_replaced_by,
    serialize_membership_entry,
    serialize_membership_type,
    serialize_organization_pending_entry,
    serialize_pending_membership_entry,
)
from core.models import MembershipRequest
from core.permissions import (
    ASTRA_VIEW_USER_DIRECTORY,
    can_view_user_directory,
    json_permission_required,
    membership_review_permissions,
)
from core.rate_limit import charge_counter, refund_request, request_client_ip
from core.text import normalize_str
from core.user_helpers import user_list_items
from core.views_groups import viewer_may_see_unsigned_agreements
from core.views_membership.committee import membership_notes_bootstrap
from core.views_utils import (
    agreement_settings_url,
    chat_link_bootstrap_context,
    get_username,
    json_error,
    json_get_only,
    settings_url,
    url_template,
)

logger = logging.getLogger(__name__)


def _is_membership_committee_viewer(request: HttpRequest) -> bool:
    return bool(membership_review_permissions(request.user)["membership_can_view"])


def _profile_context_for_user(
    *,
    fu: FreeIPAUser,
    is_self: bool,
    viewer_is_membership_committee: bool,
) -> dict[str, object]:
    data = fu._user_data

    fas_tz_name = fu.timezone
    tz_name = ""
    if fas_tz_name:
        try:
            ZoneInfo(fas_tz_name)
            tz_name = fas_tz_name
        except (ZoneInfoNotFoundError, ValueError):
            tz_name = ""

    groups_list = fu.groups_list

    # Only show FAS groups on the public profile page.
    # Using `FreeIPAGroup.all()` keeps this one cached call vs. per-group lookups.
    fas_groups = [g for g in FreeIPAGroup.all() if g.fas_group]
    fas_cns = {g.cn for g in fas_groups if g.cn}

    member_groups = {g for g in groups_list if g in fas_cns}

    sponsor_groups: set[str] = set()
    for g in fas_groups:
        cn = g.cn
        if not cn:
            continue
        if fu.username in g.sponsors:
            sponsor_groups.add(cn)

    visible_groups = sorted(member_groups | sponsor_groups, key=str.lower)
    groups = [
        {
            "cn": cn,
            "role": "sponsor" if cn in sponsor_groups else "member",
        }
        for cn in visible_groups
    ]

    show_agreements = has_enabled_agreements()
    if show_agreements:
        agreements_for_user = list_agreements_for_user(
            fu.username,
            user_groups=groups_list,
            include_disabled=False,
            applicable_only=False,
        )

        agreements = sorted([a.cn for a in agreements_for_user if a.signed], key=str.lower)

        coc_agreement = next(
            (
                a
                for a in agreements_for_user
                if a.cn == settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN and a.enabled
            ),
            None,
        )
        coc_signed = bool(coc_agreement and coc_agreement.signed)

        missing_required = missing_group_agreements(agreements_for_user, user_groups=groups_list)
        missing_agreements = [
            {
                "cn": agreement_cn,
                "required_by": sorted(required_by, key=str.lower),
            }
            for agreement_cn, required_by in sorted(missing_required.items(), key=lambda kv: kv[0].lower())
        ]
    else:
        agreements = []
        missing_agreements = []
        coc_signed = True

    def _as_list(value: object) -> list[str]:
        if isinstance(value, list):
            return [str(v).strip() for v in value if normalize_str(v)]
        if isinstance(value, str):
            s = value.strip()
            return [s] if s else []
        return []

    def _host_for_url(url: str) -> str | None:
        """Return lowercase hostname, resilient to scheme-less inputs."""

        s = url.strip()
        if not s:
            return None

        parsed = urlsplit(s)
        host = parsed.hostname
        if not host:
            parsed = urlsplit(f"//{s}")
            host = parsed.hostname

        if not host:
            return None

        host = host.lower().removesuffix(".")
        return host

    # Domain-based "clues" for common social profile URLs.
    # Keep minimal and conservative; unknown domains remain in Website.
    social_platform_domains: dict[str, tuple[str, ...]] = {
        "bluesky": ("bsky.app", "bsky.social"),
        # Mastodon instances commonly live under many different domains.
        # We special-case hostnames that contain a `mastodon` DNS label (e.g. mastodon.social,
        # www.mastodon.social, mastodon.example.org) in _social_platform_key_for_url.
        "mastodon": ("mstdn.social", "fosstodon.org", "hachyderm.io", "mstdn.jp", "meshed.cloud", "mas.to", "big.sound-city.dk"),
        # "X" is still commonly shared as twitter.com.
        "x": ("x.com", "twitter.com"),
        "linkedin": ("linkedin.com", "lnkd.in"),
        "facebook": ("facebook.com",),
        "instagram": ("instagram.com", "instagr.am"),
        "youtube": ("youtube.com", "youtu.be"),
        "reddit": ("reddit.com",),
        "tiktok": ("tiktok.com",),
        "signal": ("signal.me", "signal.group"),
    }

    def _social_platform_key_for_url(url: str) -> str | None:
        host = _host_for_url(url)
        if not host:
            return None

        # Mastodon: accept any hostname that includes a `mastodon` label (mastodon.*)
        # without maintaining an ever-growing allowlist of `mastodon.<tld>` instances.
        host_labels = [p for p in host.split(".") if p]
        if any(label == "mastodon" for label in host_labels[:-1]):
            return "mastodon"

        for platform_key, domains in social_platform_domains.items():
            if any(host == domain or host.endswith(f".{domain}") for domain in domains):
                return platform_key
        return None

    irc_nicks = _as_list(get_attr_ci(data, "fasIRCNick", []))
    # FreeIPA generally stores `fasWebsiteUrl` as a multi-valued attribute, but some
    # legacy/hand-edited records may contain multiple URLs in a single value.
    fas_website_urls: list[str] = []
    for value in _as_list(get_attr_ci(data, "fasWebsiteUrl", [])):
        if "\n" in value or "," in value:
            fas_website_urls.extend(split_list_field(value))
        else:
            fas_website_urls.append(value)
    social_urls_by_platform: dict[str, list[str]] = {platform_key: [] for platform_key in social_platform_domains}
    website_url_values: list[str] = []
    for url in fas_website_urls:
        platform_key = _social_platform_key_for_url(url)
        if platform_key:
            social_urls_by_platform[platform_key].append(url)
        else:
            website_url_values.append(url)

    membership_panel_data = membership_panel(username=fu.username)
    personal_pending_requests = membership_panel_data.pending_requests
    has_individual_membership = any(
        entry.membership.membership_type.category.is_individual for entry in membership_panel_data.entries
    )

    # The profile also lists the sponsorship requests of the organization the user represents.
    org_pending_requests = list(
        MembershipRequest.objects.open()
        .select_related("membership_type", "requested_organization")
        .filter(
            requested_username="",
            requested_organization__representative=fu.username,
        )
        .order_by("requested_at", "pk")
    )
    pending_requests = sorted(
        [*personal_pending_requests, *org_pending_requests],
        key=lambda membership_request: (membership_request.requested_at, membership_request.pk),
    )

    membership_can_request_any = membership_panel_data.can_request_any

    email_is_blacklisted = False
    if is_self and fu.email:
        # Local import: this app uses django-ses to track delivery-related blacklisting.
        from django_ses.models import BlacklistedEmail

        email_is_blacklisted = BlacklistedEmail.objects.filter(email__iexact=fu.email).exists()

    country_status = country_code_status_from_user_data(data)

    # Shaped for the API's account_setup actions: the Vue owns their wording and links.
    account_setup_required_actions: list[dict[str, object]] = []
    account_setup_recommended_actions: list[dict[str, object]] = []

    has_open_membership_request = bool(personal_pending_requests)
    has_rejected_membership_request = MembershipRequest.objects.filter(
        requested_username=fu.username,
        status=MembershipRequest.Status.rejected,
    ).exists()

    if is_self:
        if not coc_signed:
            account_setup_required_actions.append(
                {
                    "id": "coc-not-signed-alert",
                    "agreement_cn": settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN,
                }
            )

        if not country_status.is_valid:
            account_setup_required_actions.append({"id": "country-code-missing-alert"})

        if email_is_blacklisted:
            account_setup_required_actions.append({"id": "email-blacklisted-alert"})

        personal_action_required = [
            r for r in personal_pending_requests if r.status == MembershipRequest.Status.on_hold
        ]
        if personal_action_required:
            account_setup_required_actions.append(
                {
                    "id": "membership-action-required-alert",
                    "request_id": personal_action_required[0].pk,
                }
            )

        org_action_required = [r for r in org_pending_requests if r.status == MembershipRequest.Status.on_hold]
        if org_action_required:
            account_setup_required_actions.append(
                {
                    "id": "sponsorship-action-required-alert",
                    "request_id": org_action_required[0].pk,
                }
            )

        if (
            (not has_individual_membership)
            and membership_can_request_any
            and (not has_open_membership_request)
            and (not has_rejected_membership_request)
        ):
            account_setup_recommended_actions.append({"id": "membership-request-recommended-alert"})

    account_setup_required_is_rfi = any(
        action["id"] in {"membership-action-required-alert", "sponsorship-action-required-alert"}
        for action in account_setup_required_actions
    )

    profile_is_private = fu.fas_is_private
    show_membership_card = (not profile_is_private) or is_self or viewer_is_membership_committee

    profile_email = fu.email
    if (
        profile_is_private
        and not is_self
        and viewer_is_membership_committee
        and not (profile_email and country_status.code)
    ):
        # The committee reviews private profiles: fill the redacted email/country from the unredacted record.
        try:
            full_profile_user = FreeIPAUser.get(fu.username, respect_privacy=False)
        except Exception:  # noqa: BLE001  FreeIPAUser.get logged it; the profile shows the redacted values
            full_profile_user = None
        if full_profile_user is not None:
            profile_email = profile_email or full_profile_user.email
            if not country_status.code:
                full_country_status = country_code_status_from_user_data(full_profile_user._user_data)
                if full_country_status.code:
                    country_status = full_country_status

    return {
        "fu": fu,
        "profile_email": profile_email,
        "is_self": is_self,
        "country_code": country_status.code,
        "account_setup_required_actions": account_setup_required_actions,
        "account_setup_required_is_rfi": account_setup_required_is_rfi,
        "account_setup_recommended_actions": account_setup_recommended_actions,
        "show_membership_card": show_membership_card,
        "viewer_is_membership_committee": viewer_is_membership_committee,
        "social_profile_urls": [
            {"platform": platform_key, "urls": platform_urls}
            for platform_key, platform_urls in social_urls_by_platform.items()
            if platform_urls
        ],
        "membership_can_request_any": membership_can_request_any,
        "membership_entries": membership_panel_data.entries,
        "membership_pending_requests": pending_requests,
        "groups": groups,
        "agreements": agreements,
        "missing_agreements": missing_agreements,
        "timezone_name": tz_name,
        "pronouns": _value_to_text(get_attr_ci(data, "fasPronoun", "")),
        "locale": first_attr_ci(data, "fasLocale", "") or "",
        "irc_nicks": irc_nicks,
        "website_url_values": website_url_values,
        "rss_url_values": _as_list(get_attr_ci(data, "fasRssUrl", [])),
        "rhbz_email": first_attr_ci(data, "fasRHBZEmail", "") or "",
        "github_username": first_attr_ci(data, "fasGitHubUsername", "") or "",
        "gitlab_username": first_attr_ci(data, "fasGitLabUsername", "") or "",
        "gpg_keys": _as_list(get_attr_ci(data, "fasGPGKeyId", [])),
        "ssh_keys": _as_list(get_attr_ci(data, "ipasshpubkey", [])),
    }


def _build_user_profile_summary_data(context: dict[str, object]) -> dict[str, object]:
    fu = cast(FreeIPAUser, context["fu"])
    avatar_url_by_username, _avatar_resolution_count, _avatar_fallback_count = resolve_avatar_urls_for_users(
        [fu],
        width=220,
        height=220,
    )
    viewer_is_membership_committee = bool(context["viewer_is_membership_committee"])

    return {
        "full_name": fu.get_full_name(),
        "username": fu.username,
        "email": str(context["profile_email"]),
        "avatar_url": avatar_url_by_username.get(fu.username, ""),
        "viewer_is_membership_committee": viewer_is_membership_committee,
        "country_code": (cast(str | None, context["country_code"]) or "") if viewer_is_membership_committee else "",
        "pronouns": str(context["pronouns"]),
        "locale": str(context["locale"]),
        "timezone_name": str(context["timezone_name"]),
        "irc_nicks": cast(list[str], context["irc_nicks"]),
        "social_profiles": cast(list[dict[str, object]], context["social_profile_urls"]),
        "website_urls": cast(list[str], context["website_url_values"]),
        "rss_urls": cast(list[str], context["rss_url_values"]),
        "rhbz_email": str(context["rhbz_email"]),
        "github_username": str(context["github_username"]),
        "gitlab_username": str(context["gitlab_username"]),
        "gpg_keys": cast(list[str], context["gpg_keys"]),
        "ssh_keys": cast(list[str], context["ssh_keys"]),
        "is_self": bool(context["is_self"]),
    }


def _build_user_profile_groups_data(context: dict[str, object], request: HttpRequest) -> dict[str, object]:
    # Which agreements someone has not signed is for them, and for whoever may see it on the group page
    # (the group's Team Leads and membership reviewers); anyone else could rebuild what that page hides.
    missing_agreements = [
        entry
        for entry in cast(list[dict[str, object]], context["missing_agreements"])
        if context["is_self"]
        or any(
            (group := FreeIPAGroup.get(cn)) is not None and viewer_may_see_unsigned_agreements(request, group)
            for cn in cast(list[str], entry["required_by"])
        )
    ]
    return {
        "username": cast(FreeIPAUser, context["fu"]).username,
        "groups": context["groups"],
        "agreements": context["agreements"],
        "missing_agreements": missing_agreements,
        "is_self": bool(context["is_self"]),
    }


def _visible_profile_user(username: str, *, viewer_username: str) -> FreeIPAUser:
    """The account behind a normalized `username`, if the viewer may open its profile.

    Hidden and unknown accounts are the same 404.
    """
    # Service and admin accounts are hidden from the directory, so their profiles (email included)
    # are too; they can still open their own after logging in.
    if username in settings.FREEIPA_FILTERED_USERNAMES and username != viewer_username:
        raise Http404("User not found")
    fu = FreeIPAUser.get(username)
    if not fu:
        raise Http404("User not found")
    return fu


_PROFILE_LOOKUP_SCOPE = "users.profile_detail"


def _profile_lookup_key(request: HttpRequest, username: str) -> list[str] | None:
    """What looking up this profile is charged to; None when this viewer isn't limited."""
    viewer_username = get_username(request)
    # Reviewers legitimately open many profiles, and one's own profile is not harvesting.
    if username == viewer_username or _is_membership_committee_viewer(request):
        return None
    # Anonymous callers would otherwise all share one bucket (empty key parts are dropped).
    return [viewer_username or request_client_ip(request)]


def _within_profile_lookup_limit(request: HttpRequest, key_parts: list[str] | None) -> bool:
    return key_parts is None or charge_counter(
        group="rate_limit",
        scope=_PROFILE_LOOKUP_SCOPE,
        key_parts=key_parts,
        limit=settings.USER_PROFILE_RATE_LIMIT_LIMIT,
        window_seconds=settings.USER_PROFILE_RATE_LIMIT_WINDOW_SECONDS,
        username=get_username(request),
    )


def _profile_context_for_request(request: HttpRequest, username: str) -> dict[str, object]:
    username = normalize_freeipa_name(username)
    if not username:
        raise Http404("User not found")

    viewer_username = get_username(request)
    logger.debug("User profile API: username=%s viewer=%s", username, viewer_username)

    fu = _visible_profile_user(username, viewer_username=viewer_username)
    resolved_username = normalize_freeipa_name(fu.username)

    return _profile_context_for_user(
        fu=fu,
        is_self=resolved_username == viewer_username,
        viewer_is_membership_committee=_is_membership_committee_viewer(request),
    )


def _serialize_user_profile_account_setup_data(context: dict[str, object]) -> dict[str, object]:
    return {
        "required_actions": context["account_setup_required_actions"],
        "required_is_rfi": bool(context["account_setup_required_is_rfi"]),
        "recommended_actions": context["account_setup_recommended_actions"],
    }


def _serialize_user_profile_membership_data(context: dict[str, object], request: HttpRequest) -> dict[str, object]:
    fu = cast(FreeIPAUser, context["fu"])
    review_permissions = membership_review_permissions(request.user)
    membership_can_view = review_permissions["membership_can_view"]
    is_owner = bool(context["is_self"])
    pending_requests = cast(list[MembershipRequest], context["membership_pending_requests"])
    show_card = bool(context["show_membership_card"])
    # A hidden card (private profile) must not ship its memberships in the JSON either.
    entries = cast(list[MembershipPanelEntry], context["membership_entries"]) if show_card else []

    return {
        "show_card": show_card,
        "username": fu.username,
        "can_view_history": membership_can_view,
        # False for everyone else: for a private user it would reveal whether they hold or requested a membership.
        "can_request_any": is_owner and bool(context["membership_can_request_any"]),
        "is_owner": is_owner,
        "entries": [
            serialize_membership_entry(
                entry,
                can_act=is_owner,
                can_view=membership_can_view,
                can_manage=review_permissions["membership_can_manage"],
                invoice=None,
                dues_usd=None,
            )
            for entry in entries
        ],
        "pending_entries": _serialize_user_profile_pending_entries(
            pending_requests if is_owner or membership_can_view else []
        ),
    }


def _serialize_user_profile_pending_entries(requests: list[MembershipRequest]) -> list[dict[str, object]]:
    """The user's requests and those of the organizations they represent.

    The profile doesn't list an organization's memberships, so a renewal or tier change of one brings
    the membership it replaces along.
    """
    organization_requests = [request for request in requests if request.requested_organization_id is not None]
    held = get_valid_memberships_by_organization_ids(
        organization_ids=[request.requested_organization_id for request in organization_requests]
    )
    dues = request_dues_payloads(organization_requests)

    entries: list[dict[str, object]] = []
    for membership_request in requests:
        organization_id = membership_request.requested_organization_id
        # A personal request, or one of an organization since deleted, which keeps its name.
        if organization_id is None:
            entries.append(
                serialize_pending_membership_entry(
                    membership_request, organization_name=membership_request.organization_display_name
                )
            )
            continue
        replaced = membership_replaced_by(membership_request, held[organization_id])
        entries.append(
            {
                **serialize_organization_pending_entry(
                    membership_request,
                    replaced=replaced,
                    dues=dues.get(membership_request.pk),
                    organization_name=membership_request.organization_display_name,
                ),
                "replaced_membership": {
                    "membership_type": serialize_membership_type(replaced.membership_type),
                    "expires_at": replaced.expires_at.isoformat(),
                }
                if replaced
                else None,
            }
        )
    return entries


def _build_user_profile_detail_payload(context: dict[str, object], request: HttpRequest) -> dict[str, object]:
    return {
        "summary": _build_user_profile_summary_data(context),
        "groups": _build_user_profile_groups_data(context, request),
        "membership": _serialize_user_profile_membership_data(context, request),
        "account_setup": _serialize_user_profile_account_setup_data(context),
    }


@require_safe
def home(request: HttpRequest) -> HttpResponse:
    username = get_username(request)
    if not username:
        messages.error(request, "Unable to determine your username.")
        return redirect("login")
    return redirect("user-profile", username=username)


@require_safe
def user_profile(request: HttpRequest, username: str) -> HttpResponse:
    username = normalize_freeipa_name(username)
    if not username:
        raise Http404("User not found")

    viewer_username = get_username(request)
    logger.debug("User profile shell view: username=%s viewer=%s", username, viewer_username)
    # So someone who doesn't exist is the 404 page. An unknown name stays charged, so pages answer no
    # more probes than the data does; over the limit every page is the same and its data says to wait.
    lookup_key = _profile_lookup_key(request, username)
    if _within_profile_lookup_limit(request, lookup_key):
        _visible_profile_user(username, viewer_username=viewer_username)
        if lookup_key is not None:
            # The data request that follows pays for a profile that exists.
            refund_request(scope=_PROFILE_LOOKUP_SCOPE, key_parts=lookup_key)
    return render(
        request,
        "core/user_profile.html",
        {
            "profile_username": username,
            "settings_profile_url": settings_url(tab="profile"),
            "membership_history_url_template": f"{reverse('membership-audit-log')}?username=__username__",
            "membership_request_url": reverse("membership-request"),
            **membership_action_url_templates(),
            "agreements_url_template": agreement_settings_url("__agreement_cn__"),
            "agreement_detail_url_template": url_template("agreement-detail", cn="agreement_cn"),
            "settings_country_code_url": settings_url(tab="profile", highlight="country_code"),
            "settings_emails_url": settings_url(tab="emails"),
            "membership_notes": membership_notes_bootstrap(request, target_type="user", target=username),
            "membership_notes_can_view": _is_membership_committee_viewer(request),
            **chat_link_bootstrap_context(),
        },
    )


@json_get_only
def user_profile_detail_api(request: HttpRequest, username: str) -> JsonResponse:
    # Checked before the lookup so probing unknown usernames counts too.
    if not _within_profile_lookup_limit(request, _profile_lookup_key(request, normalize_freeipa_name(username))):
        return json_error("Too many profile requests. Please wait a moment and try again.", status=429)

    context = _profile_context_for_request(request, username)
    return JsonResponse(_build_user_profile_detail_payload(context, request))


@require_safe
def users(request: HttpRequest) -> HttpResponse:
    if not can_view_user_directory(request.user):
        raise Http404

    return render(request, "core/users.html")


@json_get_only
@json_permission_required(ASTRA_VIEW_USER_DIRECTORY)
def users_api(request: HttpRequest) -> JsonResponse:
    # The snapshot is already sorted by username.
    users_list = snapshot_freeipa_users()
    normalized_query = normalize_user_search_query(normalize_str(request.GET.get("q")))
    if normalized_query:
        users_list = [
            user
            for user in users_list
            if user_matches_search_query(
                normalized_query=normalized_query,
                username=user.username,
                full_name=user.full_name,
            )
        ]

    page_obj, pagination = paginate(users_list, request.GET.get("page"), 28)
    return JsonResponse({"users": user_list_items(list(page_obj.object_list)), "pagination": pagination})
