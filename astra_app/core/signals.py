"""Custom Django signals for outbound event notifications.

Canonical event registry.
"""

import logging

from django.db import models, transaction
from django.dispatch import Signal

logger = logging.getLogger(__name__)

# Account invitations
account_invitation_accepted = Signal()

# Elections
election_opened = Signal()
election_closed = Signal()
election_tallied = Signal()
election_deadline_extended = Signal()
election_quorum_met = Signal()
election_auto_start_failed = Signal()

# Membership (user-targeted)
membership_request_submitted = Signal()
membership_request_approved = Signal()
membership_request_rejected = Signal()
membership_request_rescinded = Signal()
membership_rfi_sent = Signal()
membership_rfi_replied = Signal()
membership_expiring_soon = Signal()
membership_expired = Signal()
membership_self_terminated = Signal()
account_deletion_requested = Signal()
account_deletion_pending_privilege_check = Signal()
account_deletion_approved = Signal()
account_deletion_rejected = Signal()
account_deletion_cancelled = Signal()
account_deletion_completed = Signal()

# Membership (org-targeted)
organization_membership_request_submitted = Signal()
organization_membership_request_approved = Signal()
organization_membership_request_rejected = Signal()
organization_membership_request_rescinded = Signal()
organization_membership_rfi_sent = Signal()
organization_membership_rfi_replied = Signal()
organization_membership_expiring_soon = Signal()
organization_membership_expired = Signal()
organization_membership_renewals_pending = Signal()

# Organizations
organization_claimed = Signal()
organization_created = Signal()

# Profile changes
user_country_changed = Signal()
organization_country_changed = Signal()
user_embargoed_country_changed = Signal()
organization_embargoed_country_changed = Signal()

CANONICAL_SIGNALS: dict[str, Signal] = {
    "account_invitation_accepted": account_invitation_accepted,
    "election_opened": election_opened,
    "election_closed": election_closed,
    "election_tallied": election_tallied,
    "election_deadline_extended": election_deadline_extended,
    "election_quorum_met": election_quorum_met,
    "election_auto_start_failed": election_auto_start_failed,
    "membership_request_submitted": membership_request_submitted,
    "membership_request_approved": membership_request_approved,
    "membership_request_rejected": membership_request_rejected,
    "membership_request_rescinded": membership_request_rescinded,
    "membership_rfi_sent": membership_rfi_sent,
    "membership_rfi_replied": membership_rfi_replied,
    "membership_expiring_soon": membership_expiring_soon,
    "membership_expired": membership_expired,
    "membership_self_terminated": membership_self_terminated,
    "account_deletion_requested": account_deletion_requested,
    "account_deletion_pending_privilege_check": account_deletion_pending_privilege_check,
    "account_deletion_approved": account_deletion_approved,
    "account_deletion_rejected": account_deletion_rejected,
    "account_deletion_cancelled": account_deletion_cancelled,
    "account_deletion_completed": account_deletion_completed,
    "organization_membership_request_submitted": organization_membership_request_submitted,
    "organization_membership_request_approved": organization_membership_request_approved,
    "organization_membership_request_rejected": organization_membership_request_rejected,
    "organization_membership_request_rescinded": organization_membership_request_rescinded,
    "organization_membership_rfi_sent": organization_membership_rfi_sent,
    "organization_membership_rfi_replied": organization_membership_rfi_replied,
    "organization_membership_expiring_soon": organization_membership_expiring_soon,
    "organization_membership_expired": organization_membership_expired,
    "organization_membership_renewals_pending": organization_membership_renewals_pending,
    "organization_claimed": organization_claimed,
    "organization_created": organization_created,
    "user_country_changed": user_country_changed,
    "organization_country_changed": organization_country_changed,
    "user_embargoed_country_changed": user_embargoed_country_changed,
    "organization_embargoed_country_changed": organization_embargoed_country_changed,
}


def send_on_commit(
    signal: Signal,
    *,
    sender: type[models.Model],
    instance_kwarg: str,
    pk: int,
    **kwargs: object,
) -> None:
    """Send `signal` once the transaction commits, passing the committed `sender` row as `instance_kwarg`.

    The row is re-fetched so receivers see the durable state. A row deleted before the
    hook runs is skipped with a warning: raising inside an on-commit hook would only
    abort the remaining hooks of an already-committed transaction.
    """

    def _send() -> None:
        instance = sender._default_manager.filter(pk=pk).first()
        if instance is None:
            logger.warning("send_on_commit: %s pk=%s no longer exists; signal not sent", sender.__name__, pk)
            return
        signal.send(sender=sender, **{instance_kwarg: instance}, **kwargs)

    transaction.on_commit(_send)


class MembershipExpirationCommand:
    """Sentinel sender for membership expiration management-command signals."""
