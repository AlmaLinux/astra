import logging
from collections.abc import Collection

from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.db.models import QuerySet
from django.utils import timezone
from python_freeipa import exceptions

from core.avatar_storage import delete_avatar
from core.freeipa.user import FreeIPAUser
from core.membership import terminate_membership
from core.membership_notes import CUSTOS
from core.membership_request_workflow import ignore_open_membership_requests_for_target
from core.models import (
    AccountDeletionRequest,
    Election,
    FreeIPAPermissionGrant,
    Membership,
    Organization,
    VotingCredential,
)
from core.signals import CANONICAL_SIGNALS, send_on_commit

logger = logging.getLogger(__name__)

ACCOUNT_DELETION_STATUS_EVENT_KEYS: dict[str, str] = {
    AccountDeletionRequest.Status.pending_privilege_check: "account_deletion_pending_privilege_check",
    AccountDeletionRequest.Status.approved: "account_deletion_approved",
    AccountDeletionRequest.Status.rejected: "account_deletion_rejected",
    AccountDeletionRequest.Status.cancelled: "account_deletion_cancelled",
    AccountDeletionRequest.Status.completed: "account_deletion_completed",
}


def get_account_deletion_blockers(username: str) -> tuple[list[str], list[str]]:
    blocker_codes: list[str] = []
    warnings: list[str] = []

    if Organization.objects.filter(representative=username).exists():
        blocker_codes.append("organization_representative")
        warnings.append("Manual review required because you are an organization representative.")

    if VotingCredential.objects.filter(
        freeipa_username=username,
        election__status=Election.Status.open,
    ).exists():
        blocker_codes.append("open_election")
        warnings.append("Manual review required because you have credentials for an open election.")

    return blocker_codes, warnings


def invalidate_sessions_for_freeipa_username(username: str, *, keep_session_key: str | None = None) -> int:
    """Delete the user's sessions, except `keep_session_key` (the one making the request)."""
    if not username:
        return 0
    normalized_username = username.casefold()

    invalidated = 0
    for session in Session.objects.filter(expire_date__gte=timezone.now()).exclude(session_key=keep_session_key).iterator():
        try:
            decoded_session = session.get_decoded()
        except Exception:  # noqa: BLE001  one undecodable session must not stop the sweep; logged below
            logger.warning(
                "Failed to decode session during account deletion invalidation session_key=%s",
                session.session_key,
                exc_info=True,
            )
            continue

        session_username = str(decoded_session.get("_freeipa_username") or "").strip().casefold()
        if session_username != normalized_username:
            continue

        session.delete()
        invalidated += 1

    return invalidated


def account_memberships(usernames: Collection[str]) -> QuerySet[Membership]:
    """The memberships that end with these accounts."""
    return Membership.objects.filter(target_username__in=usernames)


def account_permission_grants(usernames: Collection[str]) -> QuerySet[FreeIPAPermissionGrant]:
    """The permission grants deleted with these accounts (grants to groups stay)."""
    return FreeIPAPermissionGrant.objects.filter(
        principal_type=FreeIPAPermissionGrant.PrincipalType.user,
        principal_name__in=usernames,
    )


def delete_account(username: str, *, actor_username: str | None = None) -> int:
    """Delete a FreeIPA account and end everything Astra keyed to its username.

    The single deletion path (self-service requests and the user admin). Memberships and
    user-level permission grants are keyed by the username string, so they must not outlive
    the account. Returns the number of sessions invalidated.
    """
    blocker_codes, warnings = get_account_deletion_blockers(username)
    if blocker_codes:
        raise RuntimeError(" ".join(warnings) or f"Manual review required: {', '.join(blocker_codes)}")

    # Drop live Django sessions before removing the FreeIPA identity so a later
    # directory error cannot leave a deleted account with an active session.
    invalidated_sessions = invalidate_sessions_for_freeipa_username(username)

    # Terminate before deleting the account: a failed FreeIPA revoke must leave the account
    # (and the retryable request) in place rather than a membership with no owner.
    for membership in account_memberships([username]):
        if terminate_membership(membership=membership, actor_username=actor_username or CUSTOS) is None:
            raise RuntimeError(f"Could not revoke the {membership.membership_type.code} membership of {username}.")

    account_permission_grants([username]).delete()

    # Personal data goes with the account. Before the FreeIPA delete, so a storage failure leaves
    # the request retryable instead of a photo nobody can claim; the cache keys identify users by name.
    delete_avatar(User(username=username))

    try:
        FreeIPAUser(username, {"uid": [username]}).delete()
    except exceptions.NotFound:
        logger.info("Account deletion target already absent username=%s", username)

    ignore_open_membership_requests_for_target(
        username=username,
        actor_username=actor_username,
    )

    return invalidated_sessions


def execute_account_deletion_request(
    account_deletion_request: AccountDeletionRequest,
    *,
    actor_username: str | None = None,
) -> int:
    return delete_account(account_deletion_request.username, actor_username=actor_username)


def schedule_account_deletion_signal(
    *,
    event_key: str,
    account_deletion_request_id: int,
    actor: str,
) -> None:
    signal = CANONICAL_SIGNALS.get(event_key)
    if signal is None:
        raise ValueError(f"Unknown account deletion event key: {event_key!r}")

    send_on_commit(
        signal,
        sender=AccountDeletionRequest,
        instance_kwarg="account_deletion_request",
        pk=account_deletion_request_id,
        actor=actor,
    )