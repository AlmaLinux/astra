import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from core.form_payloads import form_errors_response
from core.forms_membership import MembershipUpdateExpiryForm
from core.membership import expiring_soon_cutoff, terminate_membership, whole_days_left
from core.membership_constants import MembershipCategoryCode
from core.membership_dues import change_membership_dues, effective_dues_usd, parse_dues_usd, payable_dues_usd
from core.models import Membership, MembershipLog, Note
from core.permissions import (
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    MEMBERSHIP_PERMISSIONS,
    json_permission_required,
    json_permission_required_any,
    page_permission_required_any,
)
from core.user_helpers import full_names_by_username
from core.views_utils import (
    DataTablesOrder,
    _normalize_str,
    datatables_payload,
    get_username,
    json_error,
    json_get_only,
    json_post_only,
    parse_datatables_request_base,
    typed_confirmation_matches,
)


def _load_active_sponsorship_memberships() -> list[Membership]:
    return list(
        Membership.objects.active()
        .filter(membership_type__category_id=MembershipCategoryCode.sponsorship)
        .select_related("target_organization", "membership_type")
        # pk breaks expiry ties so paging through the list (the export reads every page) never repeats or drops a row.
        .order_by("expires_at", "pk")
    )


def _load_dues_reasons(memberships: list[Membership]) -> dict[int, str | None]:
    """The committee's reason for each adjusted sponsorship's dues, by membership pk.

    Only dues_changed notes record the reason, and a renewal carries the waiver without
    one, so search every request of the organization, not just the current term's.
    """
    adjusted = [membership for membership in memberships if membership.dues_usd is not None]
    notes = (
        Note.objects.filter(
            action__type="dues_changed",
            membership_request__requested_organization_id__in={m.target_organization_id for m in adjusted},
        )
        .order_by("timestamp", "pk")
        .values_list("membership_request__requested_organization_id", "action__membership_type", "content")
    )
    # Ascending order, so the latest note for each organization and tier wins.
    reasons = {(organization_id, membership_type_code): content for organization_id, membership_type_code, content in notes}
    return {m.pk: reasons.get((m.target_organization_id, m.membership_type_id)) for m in adjusted}


def _build_membership_sponsor_rows(*, q: str) -> tuple[int, list[dict[str, object]]]:
    """How many sponsorships there are in all, and the rows of those matching ``q``."""
    active_sponsorships = _load_active_sponsorship_memberships()
    representative_usernames = {
        membership.target_organization.representative
        for membership in active_sponsorships
        if membership.target_organization is not None and membership.target_organization.representative
    }
    representative_full_names = full_names_by_username(representative_usernames)
    dues_reasons = _load_dues_reasons(active_sponsorships)

    now = timezone.now()
    expiring_soon_by = expiring_soon_cutoff(now=now)
    normalized_query = q.strip().lower()
    total = 0
    rows: list[dict[str, object]] = []
    for membership in active_sponsorships:
        organization = membership.target_organization
        if organization is None:
            continue
        total += 1

        rep_username = organization.representative
        rep_fullname = representative_full_names.get(rep_username.lower(), "")

        row = {
            "membership_id": membership.pk,
            "organization": {
                "id": organization.pk,
                "name": organization.name,
            },
            "representative": {
                "username": rep_username,
                "full_name": rep_fullname,
            },
            "sponsorship_level": membership.membership_type.name,
            "dues_usd": effective_dues_usd(membership),
            "dues_reason": dues_reasons.get(membership.pk),
            "days_left": whole_days_left(membership.expires_at, now=now),
            "is_expiring_soon": membership.expires_at <= expiring_soon_by,
            "expires_at": membership.expires_at.isoformat(),
        }
        if normalized_query:
            search_blob = " ".join(
                (
                    organization.name,
                    rep_username,
                    rep_fullname,
                    membership.membership_type.name,
                    # The table shows the expiry date, so it is searchable.
                    f"{membership.expires_at:%Y-%m-%d}",
                )
            ).lower()
            if normalized_query not in search_blob:
                continue
        rows.append(row)

    return total, rows


@json_get_only
@json_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_sponsors_api(request: HttpRequest) -> JsonResponse:
    try:
        draw, start, length = parse_datatables_request_base(
            request,
            additional_allowed_params={"q"},
            allow_cache_buster=True,
            expected_order=DataTablesOrder(data="membership_id", direction="asc", name="expires_at"),
        )
    except ValueError as exc:
        return json_error(str(exc), status=400)

    records_total, rows = _build_membership_sponsor_rows(q=_normalize_str(request.GET.get("q")))
    return JsonResponse(
        datatables_payload(
            draw=draw,
            records_total=records_total,
            records_filtered=len(rows),
            data=rows[start : start + length],
        )
    )


@require_safe
@page_permission_required_any(MEMBERSHIP_PERMISSIONS)
def membership_sponsors_list(request: HttpRequest) -> HttpResponse:
    initial_q = _normalize_str(request.GET.get("q"))
    return render(
        request,
        "core/sponsorship_list.html",
        {
            "initial_q": initial_q,
        },
    )


def _load_committee_membership(membership_id: int) -> Membership | JsonResponse:
    """The active membership a committee action targets, or the API's answer when there is none."""
    membership = (
        Membership.objects.active()
        .select_related("membership_type", "target_organization")
        .filter(pk=membership_id)
        .first()
    )
    if membership is None:
        # A type change replaces the row and expiry or termination ends it, so a page loaded
        # before one of those posts an id that is gone or no longer active.
        return json_error("That membership has changed or expired since the page was loaded.", status=404)
    return membership


@json_post_only
@json_permission_required(ASTRA_CHANGE_MEMBERSHIP)
@json_permission_required(ASTRA_DELETE_MEMBERSHIP)  # Managing needs both, as in permissions.py's membership_can_manage.
def membership_update_api(request: HttpRequest, membership_id: int) -> JsonResponse:
    """Save the manage membership dialog: the expiry and, for sponsorships on paid tiers, the dues.

    Only the fields that changed are recorded, all or nothing, each with its own reason
    as its committee note.
    """
    membership = _load_committee_membership(membership_id)
    if isinstance(membership, JsonResponse):
        return membership
    is_sponsorship = membership.target_organization is not None

    form = MembershipUpdateExpiryForm(request.POST)
    if not form.is_valid():
        return form_errors_response(form)
    # The committee sets an expiration DATE. Interpret that as end-of-day UTC
    # (single source of truth), and rely on timezone conversion for display.
    expires_at = datetime.datetime.combine(form.cleaned_data["expires_on"], datetime.time(23, 59, 59), tzinfo=datetime.UTC)
    expiration_reason = form.cleaned_data["expiration_reason"]
    actor_username = get_username(request)

    changed = False
    try:
        with transaction.atomic():
            # The dialog only has a dues field for sponsorships on paid tiers.
            if is_sponsorship and "dues_usd" in request.POST:
                dues_usd = payable_dues_usd(membership.membership_type, parse_dues_usd(request.POST["dues_usd"]))
                if dues_usd != effective_dues_usd(membership):
                    # Before the expiry change: the dues log copies the expiry from `membership`.
                    change_membership_dues(
                        membership=membership,
                        dues_usd=dues_usd,
                        reason=str(request.POST.get("dues_reason") or ""),
                        actor_username=actor_username,
                    )
                    changed = True
            # The committee edits a date, so an unchanged date keeps the stored timestamp.
            if expires_at.date() != membership.expires_at.astimezone(datetime.UTC).date():
                MembershipLog.create_for_expiry_change(
                    actor_username=actor_username,
                    membership_type=membership.membership_type,
                    expires_at=expires_at,
                    reason=expiration_reason,
                    target_username=membership.target_username,
                    target_organization=membership.target_organization,
                )
                changed = True
    except ValidationError as exc:
        return json_error(exc.messages[0], status=400)

    return JsonResponse({"ok": True, "changed": changed})


@json_post_only
@json_permission_required(ASTRA_CHANGE_MEMBERSHIP)
@json_permission_required(ASTRA_DELETE_MEMBERSHIP)  # Managing needs both, as in permissions.py's membership_can_manage.
def membership_terminate_api(request: HttpRequest, membership_id: int) -> JsonResponse:
    membership = _load_committee_membership(membership_id)
    if isinstance(membership, JsonResponse):
        return membership
    organization = membership.target_organization

    if organization is not None:
        confirmed = typed_confirmation_matches(request.POST.get("confirm"), organization.name)
        confirmation_error = "Type the organization name to confirm the termination."
    else:
        confirmed = typed_confirmation_matches(request.POST.get("confirm"), membership.target_username)
        confirmation_error = "Type the username to confirm the termination."
    if not confirmed:
        return json_error(confirmation_error, status=400)

    if not terminate_membership(membership=membership, actor_username=get_username(request)):
        return json_error("Failed to remove the FreeIPA group access, so the membership was not terminated.", status=500)

    return JsonResponse({"ok": True})


__all__ = [
    "membership_sponsors_api",
    "membership_update_api",
    "membership_sponsors_list",
    "membership_terminate_api",
]
