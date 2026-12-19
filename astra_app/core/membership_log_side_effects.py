from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.db import transaction

if TYPE_CHECKING:
    from core.models import Membership, MembershipLog


# MembershipLog.Action values that end a term and delete its row. Plain strings: models.py imports this module.
TERM_ENDING_ACTIONS = ("terminated", "expired")


def resolve_term_start_at(
    *,
    log: MembershipLog,
    existing: Membership | None,
    log_filter: dict[str, object],
) -> datetime.datetime:
    """Compute the start of the current uninterrupted term from membership logs."""
    from core.models import Membership, MembershipLog

    # A lapsed row is uninterrupted while an open request holds it (Membership.active). The
    # approval has already closed its own request by now, so a request-linked log counts as held.
    if existing is not None and (
        log.membership_request_id is not None
        or Membership.objects.active(at=log.created_at).filter(pk=existing.pk).exists()
    ):
        return existing.created_at

    # Walk back from the newest entry. Each entry's expiry is the real term end at that time (an
    # expiry_changed log may have shortened it). A termination or a logged lapse ends the chain;
    # lapses from before expiries were logged only show as an expiry that passed before the next entry.
    start_at = log.created_at
    later = log
    for previous in (
        MembershipLog.objects.filter(
            **log_filter,
            created_at__lt=log.created_at,
            action__in=[
                MembershipLog.Action.approved,
                MembershipLog.Action.expiry_changed,
                MembershipLog.Action.dues_changed,
                *TERM_ENDING_ACTIONS,
            ],
        )
        .select_related("membership_request")
        .order_by("-created_at", "-pk")
    ):
        if previous.action in TERM_ENDING_ACTIONS:
            break
        # An approval of a request filed before the term ended continues it, as Membership.active does.
        held = later.membership_request is not None and later.membership_request.requested_at < previous.expires_at
        if previous.expires_at <= later.created_at and not held:
            break
        if previous.action == MembershipLog.Action.approved:
            start_at = previous.created_at
        later = previous

    return start_at


def apply_membership_log_side_effects(*, log: MembershipLog) -> None:
    """Mirror a log entry onto the target's membership in the log's category.

    An approval of another type replaces the row; any other change edits it in place.
    Either way the term start carries over while the membership is uninterrupted.
    """
    from core.models import Membership, MembershipLog, MembershipTypeCategory

    if log.action not in {
        MembershipLog.Action.approved,
        MembershipLog.Action.expiry_changed,
        MembershipLog.Action.dues_changed,
        *TERM_ENDING_ACTIONS,
    }:
        return
    if not log.target_username and log.target_organization_id is None:
        # The org is deleted: CASCADE already removed its memberships.
        return

    target_filter = log.target_identity.for_membership_filter()
    category_id = log.membership_type.category_id
    with transaction.atomic():
        # Membership.save() takes the same lock; taking it first keeps the row read below current.
        MembershipTypeCategory.objects.select_for_update().only("pk").get(pk=category_id)
        category_memberships = Membership.objects.filter(**target_filter, membership_type__category_id=category_id)

        if log.action in TERM_ENDING_ACTIONS:
            category_memberships.filter(membership_type=log.membership_type).delete()
            return

        existing = category_memberships.first()
        # Only an approval grants a membership or changes its type; other actions edit the held one.
        if log.action != MembershipLog.Action.approved and (
            existing is None or existing.membership_type_id != log.membership_type_id
        ):
            raise ValidationError(f"There is no {log.membership_type.name} membership to change.")

        start_at = resolve_term_start_at(
            log=log,
            existing=existing,
            log_filter={
                **log.target_identity.for_membership_filter(),
                "membership_type__category_id": category_id,
            },
        )

        if existing is not None and existing.membership_type_id == log.membership_type_id:
            existing.expires_at = log.expires_at
            existing.dues_usd = log.dues_usd
            existing.created_at = start_at
            existing.save(update_fields=["expires_at", "dues_usd", "created_at", "updated_at"])
            return

        category_memberships.delete()
        Membership.objects.create(
            **target_filter,
            membership_type=log.membership_type,
            expires_at=log.expires_at,
            dues_usd=log.dues_usd,
            created_at=start_at,
        )
