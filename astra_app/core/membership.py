import datetime
import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum

from django.conf import settings
from django.core.cache import cache
from django.db.models import QuerySet
from django.utils import timezone

from core.country_codes import EmbargoedCountryMatch, embargoed_country_match_from_user_data
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields
from core.membership_targets import MembershipTargetIdentity, MembershipTargetKind
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeQuerySet,
    Organization,
)

logger = logging.getLogger(__name__)


_MEMBERSHIP_REVIEW_BADGE_COUNTS_CACHE_KEY = "membership_review_badge_counts:v1"
_MEMBERSHIP_REVIEW_BADGE_COUNTS_TTL_SECONDS = 60
_GONE_ACCOUNT_REQUESTS_CACHE_KEYS = {
    status: f"membership_review_gone_accounts:{status}"
    for status in (MembershipRequest.Status.pending, MembershipRequest.Status.on_hold)
}


@dataclass(frozen=True, slots=True)
class MembershipRequestEligibility:
    blocked_membership_type_codes: set[str]
    pending_membership_category_ids: set[str]


@dataclass(frozen=True, slots=True)
class MembershipRequestabilityContext:
    requestable_codes_by_category: dict[str, set[str]]
    membership_can_request_any: bool


@dataclass(frozen=True, slots=True)
class MembershipPanelEntry:
    """A held membership and what its target may request for it next."""

    membership: Membership
    request_id: int | None
    is_expiring_soon: bool
    has_pending_request_in_category: bool
    can_request_tier_change: bool
    tier_change_membership_type_code: str


@dataclass(frozen=True, slots=True)
class MembershipPanel:
    """The membership panel of a user profile or an organization page."""

    entries: list[MembershipPanelEntry]
    # Oldest first.
    pending_requests: list[MembershipRequest]
    can_request_any: bool


class FreeIPAMissingUserPolicy(StrEnum):
    treat_as_error = "treat_as_error"
    treat_as_noop = "treat_as_noop"


class FreeIPAGroupRemovalOutcome(StrEnum):
    noop_blank_input = "noop_blank_input"
    user_not_found = "user_not_found"
    already_not_member = "already_not_member"
    removed = "removed"
    failed = "failed"


@dataclass(frozen=True, slots=True)
class FreeIPARepresentativeSyncJournal:
    """The group changes a representative sync made, so they can be rolled back."""

    old_removed_group_cns: tuple[str, ...]
    new_added_group_cns: tuple[str, ...]


class FreeIPARepresentativeSyncError(RuntimeError):
    def __init__(self, *, journal: FreeIPARepresentativeSyncJournal, failure_details: dict[str, str]) -> None:
        self.journal = journal
        self.failure_details = failure_details
        details = ", ".join(f"{group_cn}: {message}" for group_cn, message in failure_details.items())
        super().__init__(f"FreeIPA representative group sync failed: {details}")


def membership_target_identity(
    *,
    username: str | None = None,
    organization: Organization | None = None,
) -> MembershipTargetIdentity | None:
    """The target named by exactly one of *username* or *organization*; None for a blank username."""
    if (username is None) == (organization is None):
        raise ValueError("Provide exactly one of username or organization.")

    if username is not None:
        return MembershipTargetIdentity.for_user(username) if username else None

    return MembershipTargetIdentity.for_organization(
        organization_id=organization.pk,
        organization_display_name=organization.name,
    )


def membership_request_queryset() -> QuerySet[MembershipRequest]:
    return MembershipRequest.objects.select_related("membership_type", "requested_organization")


def latest_request_log(membership_request: MembershipRequest, action: str) -> MembershipLog | None:
    """The request's most recent log of *action*: its current question or decision."""
    return membership_request.logs.filter(action=action).order_by("-created_at", "-pk").first()


def latest_membership_request_for_target(
    *,
    target: MembershipTargetIdentity,
    membership_category_id: str | None = None,
    statuses: Iterable[str] | None = None,
) -> MembershipRequest | None:
    if not target.identifier:
        return None

    queryset = membership_request_queryset().filter(**target.for_membership_request_filter())
    if membership_category_id:
        queryset = queryset.filter(membership_type__category_id=membership_category_id)

    if statuses is not None:
        queryset = queryset.filter(status__in=tuple(statuses))

    return queryset.order_by("-requested_at", "-pk").first()


def term_membership_request(
    *,
    membership_type: MembershipType,
    target_username: str = "",
    target_organization: Organization | None = None,
) -> MembershipRequest | None:
    """The approved request that granted the target's current term, which owns its
    lifecycle history. Every membership has one, even when granted directly
    (see create_approved_membership_request)."""
    return latest_membership_request_for_target(
        target=MembershipTargetIdentity.from_target_fields(username=target_username, organization=target_organization),
        membership_category_id=membership_type.category_id,
        statuses=[MembershipRequest.Status.approved],
    )


def compute_membership_requestability_context(
    *,
    username: str | None = None,
    organization: Organization | None = None,
    eligibility: MembershipRequestEligibility,
    held_category_ids: set[str],
) -> MembershipRequestabilityContext:
    requestable_codes_by_category: dict[str, set[str]] = {}
    for category_id, code in requestable_membership_types_for_target(
        username=username,
        organization=organization,
        eligibility=eligibility,
    ).values_list("category_id", "code"):
        requestable_codes_by_category.setdefault(category_id, set()).add(code)

    # Other tiers of a held category are offered by the tier-change CTA, so the generic
    # "Request membership" action only counts categories the target does not hold yet.
    return MembershipRequestabilityContext(
        requestable_codes_by_category=requestable_codes_by_category,
        membership_can_request_any=any(
            category_id not in held_category_ids for category_id in requestable_codes_by_category
        ),
    )


def membership_panel(*, username: str | None = None, organization: Organization | None = None) -> MembershipPanel:
    """The held memberships and open requests of a user or organization, with what it may request next."""
    target = membership_target_identity(username=username, organization=organization)
    if target is None:
        return MembershipPanel(entries=[], pending_requests=[], can_request_any=False)

    memberships = get_valid_memberships(username=username, organization=organization)
    pending_requests = list(
        MembershipRequest.objects.open()
        .filter(**target.for_membership_request_filter())
        .select_related("membership_type")
        .order_by("requested_at", "pk")
    )
    pending_category_ids = {pending_request.membership_type.category_id for pending_request in pending_requests}
    requestability = compute_membership_requestability_context(
        username=username,
        organization=organization,
        eligibility=get_membership_request_eligibility(
            username=username,
            organization=organization,
            memberships=memberships,
        ),
        held_category_ids={membership.membership_type.category_id for membership in memberships},
    )
    request_id_by_membership_type_id = resolve_request_ids_by_membership_type(
        username=username,
        organization=organization,
        membership_type_ids={membership.membership_type_id for membership in memberships},
    )
    expiring_soon_by = expiring_soon_cutoff()

    entries: list[MembershipPanelEntry] = []
    for membership in memberships:
        membership_type = membership.membership_type
        requestable_codes = requestability.requestable_codes_by_category.get(membership_type.category_id, set())
        has_pending_request_in_category = membership_type.category_id in pending_category_ids
        entries.append(
            MembershipPanelEntry(
                membership=membership,
                request_id=request_id_by_membership_type_id.get(membership.membership_type_id),
                is_expiring_soon=membership.expires_at <= expiring_soon_by,
                has_pending_request_in_category=has_pending_request_in_category,
                can_request_tier_change=(
                    any(code != membership_type.code for code in requestable_codes)
                    and not has_pending_request_in_category
                ),
                tier_change_membership_type_code=suggest_tier_change_membership_type_code(
                    current_membership_type=membership_type,
                    requestable_codes=requestable_codes,
                ),
            )
        )

    return MembershipPanel(
        entries=entries,
        pending_requests=pending_requests,
        can_request_any=requestability.membership_can_request_any,
    )


def sync_organization_representative_groups(
    *,
    old_representative: str,
    new_representative: str,
    group_cns: tuple[str, ...],
) -> FreeIPARepresentativeSyncJournal:
    """Move *group_cns* from the old representative to the new one (either may be blank).

    Raises FreeIPARepresentativeSyncError, carrying what was already changed, when any
    group fails or a named representative is not in FreeIPA.
    """
    old_user = FreeIPAUser.get(old_representative, respect_privacy=False) if old_representative else None
    new_user = FreeIPAUser.get(new_representative, respect_privacy=False) if new_representative else None
    old_groups = set(old_user.groups_list) if old_user is not None else set()
    new_groups = set(new_user.groups_list) if new_user is not None else set()

    old_removed_group_cns: list[str] = []
    new_added_group_cns: list[str] = []
    failure_details: dict[str, str] = {}

    for group_cn in group_cns:
        try:
            if old_representative:
                if old_user is None:
                    raise RuntimeError(f"old representative not found in FreeIPA: {old_representative}")
                if group_cn in old_groups:
                    old_user.remove_from_group(group_name=group_cn)
                    old_groups.discard(group_cn)
                    old_removed_group_cns.append(group_cn)

            if new_representative:
                if new_user is None:
                    raise RuntimeError(f"new representative not found in FreeIPA: {new_representative}")
                if group_cn not in new_groups:
                    new_user.add_to_group(group_name=group_cn)
                    new_groups.add(group_cn)
                    new_added_group_cns.append(group_cn)
        except Exception as exc:  # noqa: BLE001  recorded in failure_details for the sync journal
            failure_details[group_cn] = str(exc)

    journal = FreeIPARepresentativeSyncJournal(
        old_removed_group_cns=tuple(old_removed_group_cns),
        new_added_group_cns=tuple(new_added_group_cns),
    )
    if failure_details:
        raise FreeIPARepresentativeSyncError(journal=journal, failure_details=failure_details)
    return journal


def remove_previous_tier_group(
    *,
    username: str,
    group_cn: str,
    membership_request_id: int | None,
    log_prefix: str,
) -> bool:
    """Remove the group of the tier a membership was moved away from; False (logged) on failure."""
    outcome = remove_user_from_group_if_present(username=username, group_cn=group_cn)
    if outcome in {FreeIPAGroupRemovalOutcome.failed, FreeIPAGroupRemovalOutcome.user_not_found}:
        logger.error(
            "%s: on_commit old-group cleanup failed request_id=%s username=%r group_cn=%r outcome=%s",
            log_prefix,
            membership_request_id,
            username,
            group_cn,
            outcome,
        )
        return False
    return True


def sync_organization_representative_membership_groups(
    *,
    representative_username: str,
    group_cns: tuple[str, ...],
    old_group_cn_to_remove: str | None,
    membership_request_id: int | None,
    log_prefix: str,
) -> bool:
    """Apply representative-group side effects for an org membership transition.

    Runs after commit, so failures are logged for the reconcile command to repair
    rather than raised. Returns False if the representative could not be put in the
    new groups, so the caller can tell the committee.
    """

    if old_group_cn_to_remove:
        remove_previous_tier_group(
            username=representative_username,
            group_cn=old_group_cn_to_remove,
            membership_request_id=membership_request_id,
            log_prefix=log_prefix,
        )

    try:
        sync_organization_representative_groups(
            old_representative="",
            new_representative=representative_username,
            group_cns=group_cns,
        )
    except Exception:
        logger.exception(
            "%s: on_commit representative sync failed request_id=%s org_rep=%r group_cn=%r",
            log_prefix,
            membership_request_id,
            representative_username,
            ",".join(group_cns),
            extra=current_exception_log_fields(),
        )
        return False
    return True


def rollback_organization_representative_groups(
    *,
    old_representative: str,
    new_representative: str,
    journal: FreeIPARepresentativeSyncJournal,
) -> None:
    for group_cn in journal.new_added_group_cns:
        try:
            new_user = FreeIPAUser.get(new_representative, respect_privacy=False)
            if new_user is None:
                continue
            new_user.remove_from_group(group_name=group_cn)
        except Exception:
            logger.exception(
                "rollback_organization_representative_groups failed to remove new representative from group new=%r group_cn=%r",
                new_representative,
                group_cn,
                extra=current_exception_log_fields(),
            )

    for group_cn in journal.old_removed_group_cns:
        try:
            old_user = FreeIPAUser.get(old_representative, respect_privacy=False)
            if old_user is None:
                continue
            old_user.add_to_group(group_name=group_cn)
        except Exception:
            logger.exception(
                "rollback_organization_representative_groups failed to re-add old representative to group old=%r group_cn=%r",
                old_representative,
                group_cn,
                extra=current_exception_log_fields(),
            )


def remove_user_from_group_if_present(*, username: str, group_cn: str) -> FreeIPAGroupRemovalOutcome:
    """Remove *username* from *group_cn* if they are in it. FreeIPA errors are logged and
    reported as ``failed``, never raised: callers decide what a failure means for them."""
    if not username or not group_cn:
        return FreeIPAGroupRemovalOutcome.noop_blank_input

    try:
        user = FreeIPAUser.get(username, respect_privacy=False)
        if user is None:
            return FreeIPAGroupRemovalOutcome.user_not_found
        if group_cn not in user.groups_list:
            return FreeIPAGroupRemovalOutcome.already_not_member
        user.remove_from_group(group_name=group_cn)
    except Exception:
        logger.exception(
            "remove_user_from_group_if_present failed username=%s group_cn=%s",
            username,
            group_cn,
            extra=current_exception_log_fields(),
        )
        return FreeIPAGroupRemovalOutcome.failed

    return FreeIPAGroupRemovalOutcome.removed


def revoke_membership_group_access(
    membership: Membership,
    *,
    missing_user_policy: FreeIPAMissingUserPolicy,
) -> bool:
    """Remove the membership's group holder from its tier's group. False only when FreeIPA
    failed, or when the holder is not in FreeIPA and *missing_user_policy* treats that as an
    error.

    Otherwise nothing to revoke (a tier without a group, a holder already out of the group) is a
    success, so the membership can still be ended.
    """
    holder = membership.group_holder
    outcome = remove_user_from_group_if_present(username=holder, group_cn=membership.membership_type.group_cn)
    if outcome == FreeIPAGroupRemovalOutcome.failed or (
        outcome == FreeIPAGroupRemovalOutcome.user_not_found
        and missing_user_policy == FreeIPAMissingUserPolicy.treat_as_error
    ):
        logger.error(
            "revoke_membership_group_access failed membership_id=%s holder=%r group_cn=%r",
            membership.pk,
            holder,
            membership.membership_type.group_cn,
        )
        return False
    return True


def restore_membership_group_access(membership: Membership) -> bool:
    """Undo revoke_membership_group_access for a membership that turned out not to have ended.

    A membership that is gone by now gets nothing back. False only when FreeIPA failed.
    """
    current = Membership.objects.select_related("membership_type", "target_organization").filter(pk=membership.pk).first()
    if current is None or not current.group_holder or not current.membership_type.group_cn:
        return True
    try:
        FreeIPAGroup(current.membership_type.group_cn).add_member(current.group_holder)
    except Exception:
        logger.exception(
            "restore_membership_group_access failed membership_id=%s holder=%r group_cn=%r",
            current.pk,
            current.group_holder,
            current.membership_type.group_cn,
            extra=current_exception_log_fields(),
        )
        return False
    return True


def terminate_membership(
    *,
    membership: Membership,
    actor_username: str,
    reason_category: str = "",
    reason: str = "",
) -> MembershipLog | None:
    """Revoke the membership's FreeIPA access, then log and note its termination.

    None, with nothing recorded, when FreeIPA failed: a termination recorded while
    FreeIPA still grants access would be a lie. *reason_category* is the member's own
    reason when they leave; *reason* is the committee's, kept in its note.
    """
    if not revoke_membership_group_access(membership, missing_user_policy=FreeIPAMissingUserPolicy.treat_as_noop):
        return None
    return MembershipLog.create_for_termination(
        actor_username=actor_username,
        membership_type=membership.membership_type,
        target_username=membership.target_username,
        target_organization=membership.target_organization,
        reason_category=reason_category,
        reason=reason,
    )


def get_valid_memberships(
    *,
    username: str | None = None,
    organization: Organization | None = None,
) -> list[Membership]:
    """Return the current unexpired active memberships for a user or organization."""

    target = membership_target_identity(username=username, organization=organization)
    if target is None:
        return []

    return list(Membership.objects.filter(**target.for_membership_filter()).active().ordered_for_display())


def get_valid_memberships_by_organization_ids(*, organization_ids: Iterable[int]) -> dict[int, list[Membership]]:
    """Return active memberships grouped by target organization for the provided IDs."""

    normalized_org_ids = {int(organization_id) for organization_id in organization_ids}
    if not normalized_org_ids:
        return {}

    memberships = Membership.objects.filter(target_organization_id__in=normalized_org_ids).active().ordered_for_display()

    memberships_by_organization_id: dict[int, list[Membership]] = defaultdict(list)
    for membership in memberships:
        memberships_by_organization_id[membership.target_organization_id].append(membership)

    return {
        organization_id: list(memberships_by_organization_id[organization_id])
        for organization_id in normalized_org_ids
    }


def resolve_request_ids_by_membership_type(
    *,
    username: str | None = None,
    organization: Organization | None = None,
    membership_type_ids: Iterable[str],
) -> dict[str, int]:
    """Resolve approved request IDs for each membership type for a user or organization."""

    target = membership_target_identity(username=username, organization=organization)
    if target is None:
        return {}
    target_filter = target.for_membership_filter()

    membership_type_id_set = set(membership_type_ids)
    if not membership_type_id_set:
        return {}

    log_filters: dict[str, object] = {
        "membership_type_id__in": membership_type_id_set,
        "membership_request__isnull": False,
        "action": MembershipLog.Action.approved,
    }
    log_filters.update(target_filter)

    request_id_by_membership_type_id: dict[str, int] = {}
    logs = (
        MembershipLog.objects.filter(**log_filters)
        .only("membership_type_id", "membership_request_id", "created_at")
        .order_by("-created_at", "-pk")
    )
    for log in logs:
        request_id_by_membership_type_id.setdefault(log.membership_type_id, int(log.membership_request_id))

    missing = membership_type_id_set - request_id_by_membership_type_id.keys()
    if missing:
        approved_requests = (
            MembershipRequest.objects.filter(
                **target.for_membership_request_filter(),
                membership_type_id__in=missing,
                status=MembershipRequest.Status.approved,
            )
            .only("pk", "membership_type_id", "decided_at", "requested_at")
            .order_by("-decided_at", "-requested_at", "-pk")
        )
        for req in approved_requests:
            request_id_by_membership_type_id.setdefault(req.membership_type_id, int(req.pk))

    return request_id_by_membership_type_id


def country_holder_username(membership_request: MembershipRequest) -> str:
    """Whose declared country a request is checked against: the user, or the organization's representative."""
    if membership_request.requested_username:
        return membership_request.requested_username
    organization = membership_request.requested_organization
    return organization.representative if organization is not None else ""


def embargoed_country_for_request(membership_request: MembershipRequest) -> EmbargoedCountryMatch | None:
    """The embargoed country a request's approval has to be confirmed for, if any.

    Raises when FreeIPA can't be read, so "unknown" is never mistaken for "not embargoed".
    """
    username = country_holder_username(membership_request)
    if not username:
        return None
    # A private profile hides the country from other viewers, which must not defeat the check.
    holder = FreeIPAUser.get(username, respect_privacy=False)
    if holder is None:
        return None
    return embargoed_country_match_from_user_data(user_data=holder._user_data)


def visible_committee_membership_requests(
    pending_requests: Iterable[MembershipRequest],
    *,
    live_usernames: Iterable[str],
) -> list[MembershipRequest]:
    """Return only the pending/on-hold requests the committee can still act on."""

    live_username_set = {username.lower() for username in live_usernames}
    visible_requests: list[MembershipRequest] = []
    for pending_request in pending_requests:
        if pending_request.is_organization_target:
            if pending_request.requested_organization is None:
                continue
        elif pending_request.requested_username not in live_username_set:
            continue

        visible_requests.append(pending_request)

    return visible_requests


def invalidate_membership_review_badge_cache() -> None:
    """Invalidate the cached membership review badge counts."""
    try:
        cache.delete(_MEMBERSHIP_REVIEW_BADGE_COUNTS_CACHE_KEY)
    except Exception:  # noqa: BLE001  logged; the membership change must not fail on a cache outage
        # A cache outage must not fail the membership change; the badge goes stale until its TTL.
        logger.warning("Membership review badge cache invalidation failed", exc_info=True)


def record_requests_with_gone_accounts(status: str, request_ids: set[int]) -> None:
    """What the *status* queue learnt from FreeIPA, for the badge's DB-only count.

    Request ids rather than usernames: a new request under a recreated account is counted.
    """
    key = _GONE_ACCOUNT_REQUESTS_CACHE_KEYS[status]
    try:
        if cache.get(key, set()) == request_ids:
            return
        cache.set(key, request_ids, timeout=None)
    except Exception:  # noqa: BLE001  logged; the queue must render without the cache
        logger.warning("Membership review badge cache write failed", exc_info=True)
        return
    invalidate_membership_review_badge_cache()


def requests_not_known_gone() -> QuerySet[MembershipRequest]:
    """The page's rule (visible_committee_membership_requests), but DB-only.

    For the badge, which is on every page, so cold, expired and cache-failure recomputes must not
    fan out to FreeIPA, and for when FreeIPA cannot be asked.
    A deleted organization shows in the row. A deleted account doesn't, so the queue records
    the requests whose account it found gone. With that record cold they are counted again,
    until anyone opens the queue, which is where the difference would show.
    """
    try:
        gone_requests = cache.get_many(_GONE_ACCOUNT_REQUESTS_CACHE_KEYS.values())
    except Exception:  # noqa: BLE001  as for a cold record
        gone_requests = {}
    return MembershipRequest.objects.exclude(requested_username="", requested_organization__isnull=True).exclude(
        pk__in=set().union(*gone_requests.values())
    )


def get_membership_review_badge_counts() -> dict[str, int]:
    try:
        cached_counts = cache.get(_MEMBERSHIP_REVIEW_BADGE_COUNTS_CACHE_KEY)
    except Exception:  # noqa: BLE001  a cache outage recomputes the counts from the database
        cached_counts = None

    if isinstance(cached_counts, dict) and {"pending_count", "on_hold_count"}.issubset(cached_counts):
        pending_count = cached_counts["pending_count"]
        on_hold_count = cached_counts["on_hold_count"]
        if isinstance(pending_count, int) and isinstance(on_hold_count, int):
            return {
                "pending_count": pending_count,
                "on_hold_count": on_hold_count,
            }

    listed = requests_not_known_gone()
    counts = {
        "pending_count": listed.filter(status=MembershipRequest.Status.pending).count(),
        "on_hold_count": listed.filter(status=MembershipRequest.Status.on_hold).count(),
    }

    try:
        cache.set(
            _MEMBERSHIP_REVIEW_BADGE_COUNTS_CACHE_KEY,
            counts,
            timeout=_MEMBERSHIP_REVIEW_BADGE_COUNTS_TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001  logged; the counts were computed, only caching them failed
        logger.warning("Membership review badge cache write failed", exc_info=True)

    return counts


def suggest_tier_change_membership_type_code(
    *,
    current_membership_type: MembershipType,
    requestable_codes: set[str],
) -> str:
    """Suggest which tier a "Change tier" CTA should pre-fill.

    Prefers the next higher tier, falls back to the next lower one, and only
    returns the held tier when there is genuinely nothing else to move to --
    callers gate the CTA on `can_request_tier_change` before using this.
    """

    if not requestable_codes:
        return current_membership_type.code

    requestable_tiers = list(
        MembershipType.objects.filter(category=current_membership_type.category)
        .filter(code__in=requestable_codes)
        .order_by("sort_order", "code")
        .values_list("code", "sort_order")
    )
    current_sort_order = current_membership_type.sort_order

    # Tiers are ranked by ascending `sort_order` in this codebase, so the next
    # higher tier has a lower sort_order value.
    higher_ranked_tiers = [
        (code, sort_order)
        for code, sort_order in requestable_tiers
        if sort_order < current_sort_order
    ]
    if higher_ranked_tiers:
        return max(higher_ranked_tiers, key=lambda tier: (tier[1], tier[0]))[0]

    lower_ranked_tiers = [
        (code, sort_order)
        for code, sort_order in requestable_tiers
        if sort_order > current_sort_order
    ]
    if lower_ranked_tiers:
        return min(lower_ranked_tiers, key=lambda tier: (tier[1], tier[0]))[0]

    return requestable_tiers[0][0]


def expiring_soon_cutoff(*, now: datetime.datetime | None = None) -> datetime.datetime:
    """Return the end of the last UTC day in the expiring-soon window.

    Whole days, because the expiration emails count whole UTC days left: a
    membership must be renewable on the day it gets its first warning, even if it
    expires later in the day than now.
    """

    reference = now if now is not None else timezone.now()
    last_day = reference.astimezone(datetime.UTC).date() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS)
    return datetime.datetime.combine(last_day, datetime.time.max, tzinfo=datetime.UTC)


def whole_days_left(expires_at: datetime.datetime, *, now: datetime.datetime | None = None) -> int:
    """UTC calendar days from today to *expires_at*, as the expiration emails count them.

    Never negative: a membership held past its end by an open renewal request is
    still in force, so it has 0 days left rather than having "expired".
    """

    reference = now if now is not None else timezone.now()
    days = (expires_at.astimezone(datetime.UTC).date() - reference.astimezone(datetime.UTC).date()).days
    return max(days, 0)


def get_expiring_memberships(*, days: int = 0) -> list[Membership]:
    """Return all active memberships expiring within the specified days (default 0)."""

    now = timezone.now()
    threshold = now + datetime.timedelta(days=days)

    return list(
        Membership.objects.active()
        .filter(expires_at__lte=threshold, expires_at__gt=now)
        .select_related("membership_type", "membership_type__category", "target_organization")
    )


def memberships_with_open_request(memberships: Iterable[Membership]) -> dict[int, MembershipRequest]:
    """The oldest pending or on-hold request in the same category, by pk of each of *memberships* that has one."""
    memberships = list(memberships)
    open_requests = (
        MembershipRequest.objects.open().filter(
            membership_type__category_id__in={membership.membership_type.category_id for membership in memberships},
        )
        .select_related("membership_type")
        .order_by("requested_at", "pk")
    )
    open_by_key: dict[tuple[str | int, str], MembershipRequest] = {}
    for membership_request in [
        *open_requests.filter(
            requested_username__in={membership.target_username for membership in memberships},
            requested_organization__isnull=True,
        ),
        *open_requests.filter(
            requested_organization_id__in={membership.target_organization_id for membership in memberships},
        ),
    ]:
        target = membership_request.requested_organization_id or membership_request.requested_username
        open_by_key.setdefault((target, membership_request.membership_type.category_id), membership_request)

    with_open_request: dict[int, MembershipRequest] = {}
    for membership in memberships:
        key = (membership.target_username or membership.target_organization_id, membership.membership_type.category_id)
        if key in open_by_key:
            with_open_request[membership.pk] = open_by_key[key]
    return with_open_request


@dataclass(frozen=True, slots=True)
class PendingRenewal:
    """A sponsorship kept past its term by a renewal request awaiting a decision."""

    membership: Membership
    membership_request: MembershipRequest
    term_ended_at: datetime.datetime


def last_term_log(*, organization: Organization, category_id: str) -> MembershipLog | None:
    """The organization's latest log entry setting a term in the category.

    Its expiry is the real term end, also for a lapsed membership an open request keeps
    in force, and for one whose row the cleanup has already deleted.
    """
    return (
        MembershipLog.objects.filter(
            target_organization=organization,
            membership_type__category_id=category_id,
            action__in=[
                MembershipLog.Action.approved,
                MembershipLog.Action.expiry_changed,
                MembershipLog.Action.dues_changed,
            ],
        )
        .select_related("membership_type")
        .order_by("-created_at", "-pk")
        .first()
    )


def get_membership_request_eligibility(
    *,
    username: str | None = None,
    organization: Organization | None = None,
    memberships: list[Membership] | None = None,
) -> MembershipRequestEligibility:
    """Return request-eligibility sets for a user or organization target.

    *memberships* are the target's valid memberships, when the caller has already loaded them.
    """

    if memberships is None:
        memberships = get_valid_memberships(username=username, organization=organization)
    # A held tier can only be requested again (renewed) once it is expiring soon.
    expiring_soon_by = expiring_soon_cutoff()
    blocked_membership_type_codes = {
        membership.membership_type_id for membership in memberships if membership.expires_at > expiring_soon_by
    }

    target = membership_target_identity(username=username, organization=organization)
    pending_membership_category_ids: set[str] = (
        set(
            MembershipRequest.objects.open()
            .filter(**target.for_membership_request_filter())
            .values_list("membership_type__category_id", flat=True)
        )
        if target is not None
        else set()
    )

    return MembershipRequestEligibility(
        blocked_membership_type_codes=blocked_membership_type_codes,
        pending_membership_category_ids=pending_membership_category_ids,
    )


def blocking_membership_requests(
    *,
    username: str | None = None,
    organization: Organization | None = None,
) -> list[MembershipRequest]:
    """The open requests without which something could be requested; those awaiting an answer first."""
    target = membership_target_identity(username=username, organization=organization)
    if target is None:
        return []

    eligibility = get_membership_request_eligibility(username=username, organization=organization)
    without_open_requests = requestable_membership_types_for_target(
        username=username,
        organization=organization,
        eligibility=replace(eligibility, pending_membership_category_ids=set()),
    )
    open_requests = (
        membership_request_queryset()
        .open()
        .filter(
            **target.for_membership_request_filter(),
            membership_type__category_id__in=without_open_requests.values("category_id"),
        )
        .order_by("requested_at", "pk")
    )
    return sorted(open_requests, key=lambda request: request.status != MembershipRequest.Status.on_hold)


def requestable_membership_types_for_target(
    *,
    username: str | None = None,
    organization: Organization | None = None,
    eligibility: MembershipRequestEligibility,
) -> MembershipTypeQuerySet:
    """Return membership types currently requestable for the selected target."""

    target = membership_target_identity(username=username, organization=organization)
    if target is None:
        return MembershipType.objects.none()

    base = MembershipType.objects.filter(enabled=True)
    if target.kind == MembershipTargetKind.user:
        base = base.filter(category__is_individual=True)
    else:
        base = base.filter(category__is_organization=True)

    return (
        base.exclude(code__in=eligibility.blocked_membership_type_codes)
        .exclude(category_id__in=eligibility.pending_membership_category_ids)
        .exclude(group_cn="")
    )
