import logging
from collections.abc import Collection
from functools import partial

from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_safe

from core import signals as astra_signals
from core.account_invitation_reconcile import schedule_account_invitation_accepted_signal
from core.api_pagination import paginate
from core.form_payloads import TEXT_INPUT_ATTRS, form_errors_response, form_field_payload, form_payload
from core.forms_organizations import OrganizationEditForm
from core.freeipa.user import FreeIPAUser
from core.freeipa_directory import search_freeipa_users
from core.images import ALLOWED_IMAGE_FORMATS
from core.logging_extras import current_exception_log_fields
from core.membership import (
    FreeIPAMissingUserPolicy,
    FreeIPARepresentativeSyncError,
    expiring_soon_cutoff,
    get_valid_memberships,
    get_valid_memberships_by_organization_ids,
    membership_panel,
    revoke_membership_group_access,
    terminate_membership,
)
from core.membership_dues import effective_dues_usd, request_dues_payloads
from core.membership_payloads import (
    membership_action_url_templates,
    serialize_membership_entry,
    serialize_pending_membership_entry,
)
from core.membership_request_workflow import ignore_open_membership_requests_for_target
from core.models import (
    AccountInvitation,
    Membership,
    MembershipType,
    Organization,
)
from core.organization_claim import (
    build_organization_claim_url,
    read_organization_claim_token,
)
from core.organization_representative_transition import (
    apply_organization_representative_transition,
    notify_representative_change,
)
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    ASTRA_VIEW_MEMBERSHIP,
    can_view_user_directory,
    has_any_membership_manage_permission,
    has_any_membership_permission,
    json_permission_required_any,
    membership_review_permissions,
)
from core.rate_limit import allow_request
from core.signals import send_on_commit
from core.sponsorship_invoices import (
    InvoiceTerm,
    get_or_create_invoice_pdf,
    invoice_eligible,
    invoice_filename,
    invoice_number,
    invoice_storage_key,
)
from core.text import normalize_str
from core.user_helpers import try_get_user
from core.views_membership.committee import membership_notes_bootstrap
from core.views_utils import (
    BlockedAction,
    block_action_without_coc,
    block_action_without_country_code,
    get_username,
    json_error,
    json_get_only,
    json_post_only,
    send_mail_url,
    url_template,
)

logger = logging.getLogger(__name__)


def _already_represent_message(action: str) -> str:
    return (
        f"You already represent an organization and cannot {action} another. Contact the Membership "
        f"Committee ({settings.MEMBERSHIP_COMMITTEE_EMAIL}) if you need to create an additional organization."
    )


def _build_organization_representative_search_url(*, organization: Organization | None = None) -> str:
    search_url = reverse("api-organization-representatives-search")
    if organization is None:
        return search_url
    return f"{search_url}?organization_id={organization.pk}"


def _build_claim_invitation_context(
    request: HttpRequest,
    *,
    organization: Organization,
) -> dict[str, str | bool]:
    can_send_claim_invitation = False
    send_claim_invitation_url = ""
    if organization.status == Organization.Status.unclaimed:
        recipient_email = organization.primary_contact_email()
        if request.user.has_perm(ASTRA_ADD_SEND_MAIL) and recipient_email:
            can_send_claim_invitation = True
            send_claim_invitation_url = send_mail_url(
                to_type="manual",
                to=recipient_email,
                template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
                extra_context={
                    "invitation_action": "org_claim",
                    "invitation_org_id": str(organization.pk),
                    "organization_name": organization.name,
                    "claim_url": build_organization_claim_url(organization=organization),
                },
                reply_to=settings.MEMBERSHIP_COMMITTEE_EMAIL,
            )

    return {
        "can_send_claim_invitation": can_send_claim_invitation,
        "send_claim_invitation_url": send_claim_invitation_url,
    }


def _resolve_organization_claim(request: HttpRequest, token: str) -> tuple[str, Organization | None, str]:
    """A claim link's state for the viewer, its organization and its claim secret.

    "own" is the representative opening their organization's link; "ready" is claimable. Every other
    link is "invalid" without saying why, so a stranger can't learn which organization it was for
    or that somebody claimed it.
    """
    try:
        payload = read_organization_claim_token(token)
    except (signing.BadSignature, signing.SignatureExpired):
        return "invalid", None, ""

    organization = Organization.objects.filter(pk=payload.organization_id).first()
    if organization is None:
        return "invalid", None, ""
    if _is_representative(request, organization):
        return "own", organization, payload.claim_secret
    if organization.status != Organization.Status.unclaimed or organization.claim_secret != payload.claim_secret:
        return "invalid", None, ""
    return "ready", organization, payload.claim_secret


def _organization_claim_blocked(request: HttpRequest, *, username: str) -> BlockedAction | None:
    """What a claimant must fix first (sign the CoC or set a country), if anything."""
    blocked = block_action_without_coc(
        request,
        username=username,
        action_label="claim this organization",
    )
    if blocked is not None:
        return blocked

    user = FreeIPAUser.get(username)
    return block_action_without_country_code(
        request,
        user_data=user._user_data if user is not None else None,
        action_label="claim this organization",
    )


@require_GET
def organization_claim(request: HttpRequest, token: str) -> HttpResponse:
    username = get_username(request)
    state, organization, _claim_secret = _resolve_organization_claim(request, token)
    if state == "ready":
        blocked = _organization_claim_blocked(request, username=username)
        if blocked is not None:
            return blocked.page_response(request)

    return render(
        request,
        "core/organization_claim.html",
        {
            "state": state,
            "organization": organization,
            "membership_committee_email": settings.MEMBERSHIP_COMMITTEE_EMAIL,
            "claim_api_url": reverse("api-organization-claim", args=[token]),
        },
    )


@json_post_only
def organization_claim_api(request: HttpRequest, token: str) -> JsonResponse:
    username = get_username(request)
    state, organization, claim_secret = _resolve_organization_claim(request, token)
    if state == "invalid":
        return JsonResponse({"ok": False, "state": "invalid"}, status=400)
    if state == "own":
        return JsonResponse({"ok": True, "organization_id": organization.pk})
    blocked = _organization_claim_blocked(request, username=username)
    if blocked is not None:
        return json_error(blocked.reason, status=403)

    try:
        claim_completed_at = timezone.now()
        normalized_username = normalize_str(username).lower()
        with transaction.atomic():
            locked_organization = Organization.objects.select_for_update().get(pk=organization.pk)

            # Another claim may have won the race since the link was resolved.
            if (
                locked_organization.status != Organization.Status.unclaimed
                or locked_organization.claim_secret != claim_secret
            ):
                return JsonResponse({"ok": False, "state": "invalid"}, status=400)

            accepted_invitation_ids: list[int] = []

            def persist_claimed_organization(transition_organization: Organization) -> None:
                # The transition has already rotated the claim secret.
                transition_organization.save()

                pending_invitations = AccountInvitation.objects.filter(
                    organization=transition_organization,
                    dismissed_at__isnull=True,
                    accepted_at__isnull=True,
                )
                accepted_invitation_ids.clear()
                accepted_invitation_ids.extend(pending_invitations.values_list("pk", flat=True))
                pending_invitations.update(
                    accepted_at=claim_completed_at,
                    accepted_username=normalized_username,
                )

            committed_organization = apply_organization_representative_transition(
                organization_id=locked_organization.pk,
                new_representative=username,
                caller_label="organization_claim",
                actor_username=username,
                persist_changes=persist_claimed_organization,
            )

            send_on_commit(
                astra_signals.organization_claimed,
                sender=Organization,
                instance_kwarg="organization",
                pk=committed_organization.id,
                actor=username,
            )
            for invitation_id in accepted_invitation_ids:
                schedule_account_invitation_accepted_signal(invitation_id=invitation_id, actor=normalized_username)
    except FreeIPARepresentativeSyncError:
        return json_error("Failed to update FreeIPA group membership for the representative.", status=500)
    except IntegrityError:
        return json_error(_already_represent_message("claim"), status=409)

    messages.success(request, f"You now represent {committed_organization.name}.")
    return JsonResponse({"ok": True, "organization_id": organization.pk})


def _is_representative(request: HttpRequest, organization: Organization) -> bool:
    username = get_username(request)
    return bool(username and username == organization.representative)


def _can_delete_organization(request: HttpRequest, organization: Organization) -> bool:
    return request.user.has_perm(ASTRA_DELETE_MEMBERSHIP) or _is_representative(request, organization)


def _can_edit_organization(request: HttpRequest, organization: Organization) -> bool:
    if has_any_membership_manage_permission(request.user):
        return True
    return _is_representative(request, organization)


def _can_access_organization(request: HttpRequest, organization: Organization) -> bool:
    return request.user.has_perm(ASTRA_VIEW_MEMBERSHIP) or _can_edit_organization(request, organization)


def _organization_page_invoice_term(
    request: HttpRequest,
    organization: Organization,
    membership: Membership,
) -> InvoiceTerm | None:
    """Return which invoice the viewer may download/regenerate on the page, if any.

    While a renewal is due that's the renewal invoice, for the committee and the
    representative alike. Otherwise only the committee may work with the current
    term's invoice (e.g. to correct a new sponsor's welcome invoice).
    """
    if not invoice_eligible(membership):
        return None
    if membership.expires_at <= expiring_soon_cutoff():
        if has_any_membership_manage_permission(request.user) or _is_representative(request, organization):
            return InvoiceTerm.renewal
        return None
    if has_any_membership_manage_permission(request.user):
        return InvoiceTerm.current
    return None


def _serialize_sponsorship_invoice(
    request: HttpRequest,
    organization: Organization,
    membership: Membership,
) -> dict[str, str | int | bool] | None:
    term = _organization_page_invoice_term(request, organization, membership)
    if term is None:
        return None
    number = invoice_number(membership, term)
    return {
        "number": number,
        "organization_id": organization.pk,
        "available": default_storage.exists(invoice_storage_key(organization, number)),
    }


@require_GET
def organization_sponsorship_invoice(request: HttpRequest, organization_id: int, number: str) -> FileResponse:
    """Stream a stored invoice PDF to anyone who may see the organization.

    Missing organizations, invoices and denied viewers all answer 404 so none leaks which exist.
    """
    organization = get_object_or_404(Organization, pk=organization_id)
    _require_organization_access(request, organization)
    try:
        stored = default_storage.open(invoice_storage_key(organization, number), "rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    return FileResponse(stored, as_attachment=True, filename=invoice_filename(number), content_type="application/pdf")


def _require_organization_access(request: HttpRequest, organization: Organization) -> None:
    if not _can_access_organization(request, organization):
        raise Http404


def _require_organization_edit_access(request: HttpRequest, organization: Organization) -> None:
    if not _can_edit_organization(request, organization):
        raise Http404


_ORGANIZATION_CHANGE_RATE_LIMITED_MESSAGE = "Too many organization changes. Please wait a while and try again."


def _organization_change_rate_limited(username: str) -> JsonResponse | None:
    """Charge a create, delete or logo upload to the user's one budget; the 429 once it is spent.

    Without it a free account can loop create and delete: each cycle decodes and re-encodes a logo,
    stores an object and raises an `organization_created` event. Sized like the membership-request budget.
    """
    if allow_request(
        scope="organization.change",
        key_parts=[username],
        limit=settings.MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_LIMIT,
        window_seconds=settings.MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_WINDOW_SECONDS,
    ):
        return None
    logger.warning("Rate limit denied scope=organization.change username=%s", username)
    return json_error(_ORGANIZATION_CHANGE_RATE_LIMITED_MESSAGE, status=429)


def _organization_form(
    request: HttpRequest,
    organization: Organization | None,
    data: object = None,
    files: object = None,
) -> OrganizationEditForm:
    """The create (organization None) or edit form; membership admins also pick the representative."""
    if organization is None:
        return OrganizationEditForm(data, files, can_select_representatives=request.user.has_perm(ASTRA_ADD_MEMBERSHIP))
    return OrganizationEditForm(
        data,
        files,
        instance=organization,
        can_select_representatives=request.user.has_perm(ASTRA_CHANGE_MEMBERSHIP),
    )


def _organization_create_blocked(request: HttpRequest, *, username: str) -> BlockedAction | None:
    """What stops this user creating an organization: an unsigned CoC, or already representing one.

    Membership admins may create organizations for others whatever they represent themselves.
    """
    blocked = block_action_without_coc(request, username=username, action_label="create an organization")
    if blocked is not None:
        return blocked
    if not request.user.has_perm(ASTRA_ADD_MEMBERSHIP) and Organization.objects.filter(representative=username).exists():
        return BlockedAction(reason=_already_represent_message("create"), fix_url=reverse("organizations"))
    return None


def _render_organization_form_shell(request: HttpRequest, *, organization: Organization | None) -> HttpResponse:
    form = _organization_form(request, organization)
    show_representatives = "representative" in form.fields
    if organization is None:
        api_url = reverse("api-organization-create-detail")
        submit_url = reverse("api-organization-create")
        cancel_url = reverse("organizations")
        membership_request_url_template = url_template("organization-membership-request", organization_id="organization_id")
    else:
        api_url = reverse("api-organization-edit-detail", args=[organization.pk])
        submit_url = reverse("api-organization-edit", args=[organization.pk])
        cancel_url = reverse("organization-detail", args=[organization.pk])
        membership_request_url_template = ""

    return render(
        request,
        "core/organization_form.html",
        {
            "organization": organization,
            "show_representatives": show_representatives,
            "api_url": api_url,
            "submit_url": submit_url,
            "cancel_url": cancel_url,
            "membership_request_url_template": membership_request_url_template,
            "representative_search_url": (
                _build_organization_representative_search_url(organization=organization) if show_representatives else ""
            ),
        },
    )


def _filter_organization_queryset_by_search(
    orgs: QuerySet[Organization],
    *,
    q: str,
    can_manage_memberships: bool,
    matched_representative_usernames: Collection[str] | None = None,
) -> QuerySet[Organization]:
    if not q:
        return orgs

    name_query = q
    if can_manage_memberships:
        status_tokens = {
            "is:claimed": ~Q(representative=""),
            "is:unclaimed": Q(representative=""),
        }
        q_terms = q.split()
        matched_statuses = {term.lower() for term in q_terms if term.lower() in status_tokens}
        membership_type_tokens = {
            term.lower().removeprefix("is:")
            for term in q_terms
            if term.lower().startswith("is:") and term.lower() not in status_tokens
        }

        matched_membership_type_codes = set(
            MembershipType.objects.filter(
                category__is_organization=True,
                code__in=membership_type_tokens,
            ).values_list("code", flat=True)
        )

        if matched_membership_type_codes:
            now = timezone.now()
            for membership_type_code in sorted(matched_membership_type_codes):
                orgs = orgs.filter(
                    memberships__membership_type_id=membership_type_code,
                    memberships__expires_at__gt=now,
                )
            orgs = orgs.distinct()

        recognized_tokens = {
            *status_tokens,
            *(f"is:{membership_type_code}" for membership_type_code in matched_membership_type_codes),
        }

        name_query = " ".join(term for term in q_terms if term.lower() not in recognized_tokens)
        if len(matched_statuses) == 1:
            orgs = orgs.filter(status_tokens[matched_statuses.pop()])
        elif len(matched_statuses) > 1:
            orgs = orgs.none()

    if name_query:
        matched_representatives = set(matched_representative_usernames or ())

        name_or_representative_filter = Q(name__icontains=name_query)
        if matched_representatives:
            name_or_representative_filter |= Q(representative__in=matched_representatives)

        orgs = orgs.filter(name_or_representative_filter)
    return orgs


def _organization_card_page(
    card_orgs: QuerySet[Organization],
    *,
    q: str,
    page: str,
    can_manage_memberships: bool,
    matched_representative_usernames: Collection[str],
) -> tuple[list[Organization], dict[str, object]]:
    """One organizations card's matches on the requested page, and its pagination payload."""
    filtered_orgs = _filter_organization_queryset_by_search(
        card_orgs,
        q=q,
        can_manage_memberships=can_manage_memberships,
        matched_representative_usernames=matched_representative_usernames,
    )
    page_obj, pagination = paginate(filtered_orgs, page, 24)
    return list(page_obj.object_list), pagination


@require_GET
def organizations(request: HttpRequest) -> HttpResponse:
    return render(request, "core/organizations.html")


def organizations_visible_to(*, can_manage_memberships: bool) -> QuerySet[Organization]:
    """Organizations a viewer may list: everything for membership reviewers, else claimed ones with an active membership."""
    active_memberships = Membership.objects.filter(target_organization_id=OuterRef("pk")).active()

    orgs = Organization.objects.annotate(
        has_active_memberships=Exists(active_memberships),
        has_sponsorship_memberships=Exists(
            active_memberships.filter(membership_type__category_id="sponsorship")
        ),
    ).order_by("name", "id")

    if not can_manage_memberships:
        orgs = orgs.filter(has_active_memberships=True).exclude(representative="")
    return orgs


@json_get_only
def organizations_api(request: HttpRequest) -> JsonResponse:
    username = get_username(request)
    can_manage_memberships = has_any_membership_permission(request.user)
    orgs = organizations_visible_to(can_manage_memberships=can_manage_memberships)

    my_organization = (
        Organization.objects.filter(representative=username)
        .order_by("name", "id")
        .first()
        if username
        else None
    )

    q_sponsor = normalize_str(request.GET.get("q_sponsor"))
    q_mirror = normalize_str(request.GET.get("q_mirror"))
    page_sponsor = normalize_str(request.GET.get("page_sponsor"))
    page_mirror = normalize_str(request.GET.get("page_mirror"))

    representative_matches_by_query: dict[str, set[str]] = {}
    if can_view_user_directory(request.user):
        search_queries = {
            search_query
            for search_query in (q_sponsor, q_mirror)
            if search_query
        }
        for search_query in search_queries:
            representative_matches_by_query[search_query] = {
                user.username for user in search_freeipa_users(query=search_query, limit=100) if user.username
            }

    sponsor_orgs, sponsor_pagination = _organization_card_page(
        orgs.filter(has_sponsorship_memberships=True),
        q=q_sponsor,
        page=page_sponsor,
        can_manage_memberships=can_manage_memberships,
        matched_representative_usernames=representative_matches_by_query.get(q_sponsor, set()),
    )
    mirror_orgs, mirror_pagination = _organization_card_page(
        orgs.filter(has_sponsorship_memberships=False),
        q=q_mirror,
        page=page_mirror,
        can_manage_memberships=can_manage_memberships,
        matched_representative_usernames=representative_matches_by_query.get(q_mirror, set()),
    )

    my_organizations = [my_organization] if my_organization is not None else []
    memberships_by_id = get_valid_memberships_by_organization_ids(
        organization_ids={organization.pk for organization in [*sponsor_orgs, *mirror_orgs, *my_organizations]},
    )

    def card_item(organization: Organization, *, link_to_detail: bool) -> dict[str, object]:
        return {
            "id": organization.pk,
            "name": organization.name,
            "status": organization.status,
            "logo_url": organization.logo.url if organization.logo else "",
            "link_to_detail": link_to_detail,
            "memberships": [
                {"code": membership.membership_type.code, "name": membership.membership_type.name}
                for membership in memberships_by_id.get(organization.pk, [])
            ],
        }

    # Only the membership committee opens other organizations' pages from the cards.
    return JsonResponse(
        {
            # The committee also sees organizations without memberships in the mirror card.
            "can_manage_memberships": can_manage_memberships,
            "my_organization": card_item(my_organization, link_to_detail=True) if my_organization is not None else None,
            "sponsor_card": {
                "q": q_sponsor,
                "items": [card_item(org, link_to_detail=can_manage_memberships) for org in sponsor_orgs],
                "pagination": sponsor_pagination,
            },
            "mirror_card": {
                "q": q_mirror,
                "items": [card_item(org, link_to_detail=can_manage_memberships) for org in mirror_orgs],
                "pagination": mirror_pagination,
            },
        }
    )


@json_get_only
def organization_detail_page_api(request: HttpRequest, organization_id: int) -> JsonResponse:
    organization = get_object_or_404(Organization, pk=organization_id)
    _require_organization_access(request, organization)

    representative_username = organization.representative
    representative_full_name = ""
    if representative_username:
        representative_user = try_get_user(representative_username)
        if representative_user is not None:
            representative_full_name = representative_user.full_name

    is_representative = _is_representative(request, organization)
    can_request_membership = is_representative or request.user.has_perm(ASTRA_ADD_MEMBERSHIP)
    review_permissions = membership_review_permissions(request.user)
    can_view = bool(review_permissions["membership_can_view"])
    can_manage = review_permissions["membership_can_manage"]
    panel = membership_panel(organization=organization)
    held_codes_by_category = {
        entry.membership.membership_type.category_id: entry.membership.membership_type_id for entry in panel.entries
    }
    request_dues = request_dues_payloads(panel.pending_requests)

    return JsonResponse(
        {
            "organization": {
                "id": organization.pk,
                "name": organization.name,
                "status": organization.status,
                "is_representative": is_representative,
                "website": organization.website,
                "logo_url": organization.logo.url if organization.logo else "",
                # Header actions, mirroring the user profile membership card.
                "can_view_history": can_view,
                "can_request_any": can_request_membership and panel.can_request_any,
                "can_request_membership": can_request_membership,
                "memberships": [
                    serialize_membership_entry(
                        entry,
                        can_act=can_request_membership,
                        can_view=can_view,
                        can_manage=can_manage,
                        invoice=_serialize_sponsorship_invoice(request, organization, entry.membership),
                        dues_usd=effective_dues_usd(entry.membership),
                    )
                    for entry in panel.entries
                ],
                # Newest first, unlike the user profile.
                "pending_memberships": [
                    {
                        **serialize_pending_membership_entry(membership_request),
                        # The held membership the request would renew or change, so it is not shown as a second one.
                        "replaces_membership_type_code": held_codes_by_category.get(
                            membership_request.membership_type.category_id
                        ),
                        "dues": request_dues.get(membership_request.pk),
                    }
                    for membership_request in reversed(panel.pending_requests)
                ],
                "representative": {
                    "username": representative_username,
                    "full_name": representative_full_name or representative_username,
                },
                "contact_groups": [
                    {
                        "key": "business",
                        "name": organization.business_contact_name,
                        "email": organization.business_contact_email,
                        "phone": organization.business_contact_phone,
                    },
                    {
                        "key": "marketing",
                        "name": organization.pr_marketing_contact_name,
                        "email": organization.pr_marketing_contact_email,
                        "phone": organization.pr_marketing_contact_phone,
                    },
                    {
                        "key": "technical",
                        "name": organization.technical_contact_name,
                        "email": organization.technical_contact_email,
                        "phone": organization.technical_contact_phone,
                    },
                ],
                "address": {
                    "street": organization.street,
                    "city": organization.city,
                    "state": organization.state,
                    "postal_code": organization.postal_code,
                    "country_code": organization.country_code,
                },
                "billing_notes": organization.billing_notes,
            },
        }
    )


@require_GET
def organization_create(request: HttpRequest) -> HttpResponse:
    blocked = _organization_create_blocked(request, username=get_username(request))
    if blocked is not None:
        return blocked.page_response(request)
    return _render_organization_form_shell(request, organization=None)


@json_get_only
def organization_form_detail_api(request: HttpRequest, organization_id: int | None = None) -> JsonResponse:
    """The create form (no organization_id) or an organization's edit form, with its current values."""
    if organization_id is None:
        blocked = _organization_create_blocked(request, username=get_username(request))
        if blocked is not None:
            return json_error(blocked.reason, status=403)
        organization = None
    else:
        organization = get_object_or_404(Organization, pk=organization_id)
        _require_organization_edit_access(request, organization)

    form = _organization_form(request, organization)
    representative_full_name = ""
    if "representative" in form.fields and organization is not None and organization.representative:
        representative_user = try_get_user(organization.representative)
        if representative_user is not None:
            representative_full_name = representative_user.full_name

    return JsonResponse(
        {
            "logo_url": organization.logo.url if organization is not None and organization.logo else "",
            "representative_full_name": representative_full_name,
            # What `clean_logo_upload` accepts, for the upload's hint.
            "logo_formats": ALLOWED_IMAGE_FORMATS,
            "logo_max_bytes": settings.IMAGE_UPLOAD_MAX_BYTES,
            "form": form_payload(form, partial(form_field_payload, allowed_attrs=TEXT_INPUT_ATTRS)),
        }
    )


@json_post_only
def organization_create_api(request: HttpRequest) -> JsonResponse:
    username = get_username(request)
    blocked = _organization_create_blocked(request, username=username)
    if blocked is not None:
        return json_error(blocked.reason, status=403)

    # Every attempt counts, as for avatars: validating the logo is the expensive part.
    if (rate_limited := _organization_change_rate_limited(username)) is not None:
        return rate_limited

    form = _organization_form(request, None, request.POST, request.FILES)
    if not form.is_valid():
        return form_errors_response(form)

    organization = form.save(commit=False)
    can_select_representatives = "representative" in form.fields
    if can_select_representatives:
        selected = form.cleaned_data["representative"]
        if not selected and Organization.objects.filter(representative=username).exists():
            form.add_error("representative", "You already represent an organization. Select a different representative.")
            return form_errors_response(form)
        organization.representative = selected or username
    else:
        organization.representative = username

    try:
        # Atomic so a storage error while writing the logo does not leave an organization without it.
        with transaction.atomic():
            organization.save()
    except IntegrityError:
        # Lost a race with another save of the same representative.
        if can_select_representatives:
            form.add_error("representative", "That user is already the representative of another organization.")
        else:
            form.add_error(None, _already_represent_message("create"))
        return form_errors_response(form)

    # Somebody who creates their own organization knows; somebody else named by the committee does not.
    if organization.representative != username:
        notify_representative_change(
            organization=organization, old_representative="", new_representative=organization.representative
        )

    send_on_commit(
        astra_signals.organization_created,
        sender=Organization,
        instance_kwarg="organization",
        pk=organization.id,
        actor=username,
    )

    messages.success(request, "Organization created.")
    # Only the representative can request a membership, so the page sends them on to do so.
    return JsonResponse(
        {"ok": True, "id": organization.pk, "is_representative": organization.representative == username}
    )


@json_get_only
@json_permission_required_any({ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP})
def organization_representatives_search_api(request: HttpRequest) -> HttpResponse:
    q = normalize_str(request.GET.get("q"))
    if not q:
        return JsonResponse({"users": []})

    taken = Organization.objects.exclude(representative="")
    organization_id = normalize_str(request.GET.get("organization_id"))
    if organization_id and organization_id.isdigit():
        # The edited organization's own representative stays selectable.
        taken = taken.exclude(pk=int(organization_id))
    organization_names = dict(taken.values_list("representative", "name"))

    # Taken people are listed too, so they don't look like missing accounts. They have their own
    # allowance: the search fetches enough rows that they can't push free people out of the results.
    limit = 20
    users: list[dict[str, str]] = []
    listed = {True: 0, False: 0}
    for user in search_freeipa_users(query=q, limit=limit + len(organization_names)):
        represented = organization_names.get(user.username, "")
        if listed[bool(represented)] < limit:
            listed[bool(represented)] += 1
            users.append(
                {
                    "username": user.username,
                    "full_name": user.full_name,
                    "represented_organization_name": represented,
                }
            )
    return JsonResponse({"users": users})


@require_safe
def organization_detail(request: HttpRequest, organization_id: int) -> HttpResponse:
    organization = get_object_or_404(Organization, pk=organization_id)
    _require_organization_access(request, organization)
    is_representative = _is_representative(request, organization)
    review_permissions = membership_review_permissions(request.user)
    membership_notes = None
    if review_permissions["membership_can_view"]:
        membership_notes = membership_notes_bootstrap(request, target_type="org", target=str(organization.pk))
    claim_invitation_context = _build_claim_invitation_context(request, organization=organization)

    return render(
        request,
        "core/organization_detail.html",
        {
            "organization": organization,
            "can_edit_organization": _can_edit_organization(request, organization),
            "can_delete_organization": _can_delete_organization(request, organization),
            "is_representative": is_representative,
            "can_send_claim_invitation": claim_invitation_context["can_send_claim_invitation"],
            "send_claim_invitation_url": claim_invitation_context["send_claim_invitation_url"],
            "membership_request_url": reverse("organization-membership-request", args=[organization.pk]),
            "membership_history_url": f"{reverse('membership-audit-log')}?organization={organization.pk}",
            "membership_committee_email": settings.MEMBERSHIP_COMMITTEE_EMAIL,
            **membership_action_url_templates(),
            "sponsorship_invoice_regenerate_url_template": url_template(
                "api-organization-sponsorship-invoice-regenerate",
                fixed={"organization_id": organization.pk},
                membership_type_code="membership_type_code",
            ),
            # Send Mail is permission-gated; other viewers get plain mailto: links.
            "send_mail_url_template": (
                f"{reverse('send-mail')}?type=manual&to=__email__" if request.user.has_perm(ASTRA_ADD_SEND_MAIL) else ""
            ),
            "membership_notes": membership_notes,
        },
    )



@json_post_only
def organization_delete_api(request: HttpRequest, organization_id: int) -> JsonResponse:
    organization = get_object_or_404(Organization, pk=organization_id)
    # Organizations the viewer can't delete are reported as missing so their existence isn't leaked.
    if not _can_delete_organization(request, organization):
        raise Http404

    if (rate_limited := _organization_change_rate_limited(get_username(request))) is not None:
        return rate_limited

    # Each membership is revoked and then logged, so a later FreeIPA failure leaves no revoked
    # membership unrecorded. CASCADE on Membership.target_organization deletes the rows.
    actor_username = get_username(request)
    now = timezone.now()
    for membership in Membership.objects.select_related("membership_type", "target_organization").filter(
        target_organization=organization
    ):
        # An expired row still grants FreeIPA access until membership_expired_cleanup runs, and
        # that cleanup can't run once the row is deleted; it ended already, so it isn't "terminated".
        if membership.expires_at > now:
            ended = terminate_membership(membership=membership, actor_username=actor_username) is not None
        else:
            ended = revoke_membership_group_access(membership, missing_user_policy=FreeIPAMissingUserPolicy.treat_as_noop)
        if not ended:
            return json_error("Failed to remove the representative from the FreeIPA group.", status=502)

    with transaction.atomic():
        ignore_open_membership_requests_for_target(
            organization=organization,
            actor_username=actor_username,
        )

        logo_name = organization.logo.name
        organization.delete()
    # The upload is personal data and public: it must not outlive the organization. After the
    # commit, so a failed delete does not strip a logo the organization still shows.
    if logo_name:
        try:
            default_storage.delete(logo_name)
        except Exception:
            logger.exception("Failed to delete organization logo name=%s", logo_name, extra=current_exception_log_fields())
    messages.success(request, f"{organization.name} was deleted.")
    return JsonResponse({"ok": True})


@json_post_only
def organization_sponsorship_invoice_regenerate_api(
    request: HttpRequest,
    organization_id: int,
    membership_type_code: str,
) -> JsonResponse:
    organization = Organization.objects.filter(pk=organization_id).first()
    membership = (
        next(
            (
                membership
                for membership in get_valid_memberships(organization=organization)
                if membership.membership_type_id == membership_type_code
            ),
            None,
        )
        if organization is not None
        else None
    )
    term = _organization_page_invoice_term(request, organization, membership) if membership is not None else None
    if term is None:
        raise Http404

    # Rendering is CPU-heavy, so cap how often one user can trigger it.
    if not allow_request(
        scope="sponsorship_invoice_regenerate",
        key_parts=[str(organization.pk), get_username(request)],
        limit=settings.SPONSORSHIP_INVOICE_REGENERATE_LIMIT,
        window_seconds=settings.SPONSORSHIP_INVOICE_REGENERATE_WINDOW_SECONDS,
    ):
        return json_error("Too many invoice regenerations. Please try again later.", status=429)

    try:
        get_or_create_invoice_pdf(membership, term, actor_username=get_username(request), regenerate=True)
    except Exception:
        logger.exception(
            "organization_sponsorship_invoice_regenerate: failed org_id=%s membership_id=%s",
            organization.pk,
            membership.pk,
            extra=current_exception_log_fields(),
        )
        return json_error("The invoice could not be generated. Please try again later.", status=500)
    return JsonResponse({"ok": True})


@require_GET
def organization_edit(request: HttpRequest, organization_id: int) -> HttpResponse:
    organization = get_object_or_404(Organization, pk=organization_id)
    _require_organization_edit_access(request, organization)
    return _render_organization_form_shell(request, organization=organization)


@json_post_only
def organization_edit_api(request: HttpRequest, organization_id: int) -> JsonResponse:
    organization = get_object_or_404(Organization, pk=organization_id)
    _require_organization_edit_access(request, organization)

    if "logo" in request.FILES and (rate_limited := _organization_change_rate_limited(get_username(request))) is not None:
        return rate_limited

    # Validation copies the posted values onto the instance, so remember the old ones first.
    old_country_code = organization.country_code
    old_representative = organization.representative
    form =_organization_form(request, organization, request.POST, request.FILES)
    if not form.is_valid():
        return form_errors_response(form)

    updated_org = form.save(commit=False)
    changed_fields = list(form.changed_data)
    actor_username = get_username(request)
    persisted_organization = updated_org

    def persist_edited_organization(locked_organization: Organization) -> None:
        # Copy only what the form changed: the loaded row may be stale, and a blind save would
        # overwrite a concurrent representative change or claim.
        for field_name in changed_fields:
            if field_name == "representative":
                continue
            setattr(locked_organization, field_name, getattr(updated_org, field_name))
        locked_organization.save()

    # The page carries the representative it was rendered with. A save that did not change it must
    # not undo what happened since (e.g. the invitee claiming the organization); without the
    # baseline the posted value is taken as the committee's choice.
    rendered_representative = request.POST.get("initial-representative")
    representative_edited = "representative" in form.fields and (
        rendered_representative is None or form.cleaned_data["representative"] != normalize_str(rendered_representative)
    )
    try:
        if representative_edited:
            persisted_organization = apply_organization_representative_transition(
                organization_id=organization.pk,
                new_representative=form.cleaned_data["representative"],
                caller_label="organization_edit",
                actor_username=actor_username,
                persist_changes=persist_edited_organization,
            )
        else:
            with transaction.atomic():
                persisted_organization = Organization.objects.select_for_update().get(pk=organization.pk)
                # The actor may have lost the representative role since the first check.
                _require_organization_edit_access(request, persisted_organization)
                persist_edited_organization(persisted_organization)
    except IntegrityError:
        form.add_error("representative", "That user is already the representative of another organization.")
        return form_errors_response(form)
    except FreeIPARepresentativeSyncError:
        logger.exception(
            "organization_edit: failed to sync representative groups org_id=%s old=%r new=%r",
            organization.pk,
            organization.representative,
            form.cleaned_data["representative"],
            extra=current_exception_log_fields(),
        )
        return json_error("Failed to update FreeIPA group membership for the representative.", status=502)

    if "country_code" in changed_fields:
        send_on_commit(
            astra_signals.organization_country_changed,
            sender=Organization,
            instance_kwarg="organization",
            pk=persisted_organization.pk,
            old_country=old_country_code,
            new_country=persisted_organization.country_code,
            actor=actor_username,
        )

    # One message for the save, which the organization's page shows.
    new_representative = persisted_organization.representative
    name = persisted_organization.name
    outcomes: list[str] = []
    if representative_edited and new_representative != old_representative:
        outcomes.append(
            f"{new_representative} now represents {name}."
            if new_representative
            else f"{name} has no representative now."
        )
    if not outcomes or set(changed_fields) - {"representative"}:
        outcomes.insert(0, "Details saved.")
    messages.success(request, " ".join(outcomes))

    return JsonResponse({"ok": True, "id": organization.pk})
