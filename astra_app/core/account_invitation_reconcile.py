import re
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Max, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from core import signals as astra_signals
from core.models import AccountInvitation, AccountInvitationSend
from core.signals import send_on_commit
from core.text import normalize_str

# The alphabet and length of the signed tokens `make_account_invitation_token` issues.
_INVITATION_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_:.\-]{1,512}")


def load_account_invitation_from_token(invitation_token: str) -> AccountInvitation | None:
    """Look up a pending invitation by its stored token (the bearer secret).

    Dismissed and already accepted invitations do not resolve.

    Links expire ACCOUNT_INVITATION_TOKEN_TTL_SECONDS after the last queued send
    (or after creation, if none was recorded), so a resend renews them.
    """
    normalized_token = normalize_str(invitation_token)
    # Every reader (login, registration, the session) comes through here, so a malformed
    # query value never reaches the ORM, which refuses NUL bytes with ValueError.
    if not _INVITATION_TOKEN_SHAPE.fullmatch(normalized_token):
        return None

    cutoff = timezone.now() - timedelta(seconds=settings.ACCOUNT_INVITATION_TOKEN_TTL_SECONDS)
    return (
        AccountInvitation.objects.filter(
            invitation_token=normalized_token, dismissed_at__isnull=True, accepted_at__isnull=True
        )
        .annotate(
            link_issued_at=Coalesce(
                Max("sends__sent_at", filter=Q(sends__result=AccountInvitationSend.Result.queued)),
                "invited_at",
            )
        )
        .filter(link_issued_at__gte=cutoff)
        .first()
    )


def schedule_account_invitation_accepted_signal(*, invitation_id: int, actor: str) -> None:
    send_on_commit(
        astra_signals.account_invitation_accepted,
        sender=AccountInvitation,
        instance_kwarg="account_invitation",
        pk=invitation_id,
        actor=actor,
    )


def persist_non_org_invitation_acceptance(
    *,
    invitation: AccountInvitation,
    matched_usernames: list[str],
    actor_username: str,
    now: datetime,
    accepted_username: str = "",
    merge_matched_usernames: bool = False,
) -> bool:
    normalized_matches = sorted({str(username or "").strip().lower() for username in matched_usernames if str(username or "").strip()})
    normalized_accepted_username = str(accepted_username or "").strip().lower()
    normalized_actor_username = str(actor_username or "").strip().lower()

    if invitation.pk is None:
        accepted_transition = invitation.organization_id is None and invitation.accepted_at is None
        invitation.freeipa_matched_usernames = normalized_matches
        invitation.freeipa_last_checked_at = now
        update_fields = ["freeipa_matched_usernames", "freeipa_last_checked_at"]
        if invitation.organization_id is None:
            invitation.accepted_at = invitation.accepted_at or now
            update_fields.insert(0, "accepted_at")
            if normalized_accepted_username and not invitation.accepted_username:
                invitation.accepted_username = normalized_accepted_username
                update_fields.insert(1, "accepted_username")
        invitation.save(update_fields=update_fields)
        return accepted_transition

    with transaction.atomic():
        locked_invitation = AccountInvitation.objects.select_for_update().get(pk=invitation.pk)
        accepted_transition = False
        update_fields = ["freeipa_matched_usernames", "freeipa_last_checked_at"]

        if merge_matched_usernames:
            combined_matches = set(locked_invitation.freeipa_matched_usernames)
            combined_matches.update(normalized_matches)
            locked_invitation.freeipa_matched_usernames = sorted(combined_matches)
        else:
            locked_invitation.freeipa_matched_usernames = normalized_matches
        locked_invitation.freeipa_last_checked_at = now

        if locked_invitation.organization_id is None:
            if locked_invitation.accepted_at is None:
                locked_invitation.accepted_at = now
                update_fields.insert(0, "accepted_at")
                accepted_transition = True
            if normalized_accepted_username and not locked_invitation.accepted_username:
                locked_invitation.accepted_username = normalized_accepted_username
                update_fields.insert(1 if accepted_transition else 0, "accepted_username")

        locked_invitation.save(update_fields=update_fields)

        invitation.organization_id = locked_invitation.organization_id
        invitation.accepted_at = locked_invitation.accepted_at
        invitation.accepted_username = locked_invitation.accepted_username
        invitation.freeipa_matched_usernames = list(locked_invitation.freeipa_matched_usernames)
        invitation.freeipa_last_checked_at = locked_invitation.freeipa_last_checked_at

    if accepted_transition:
        schedule_account_invitation_accepted_signal(invitation_id=invitation.pk, actor=normalized_actor_username)
    return accepted_transition


def invitation_is_for_email(invitation: AccountInvitation, email: str) -> bool:
    """Whether `email` is the address the invitation was sent to.

    Login and password reset may only use an invitation addressed to the account's own email:
    its link can be planted in someone else's session or reset link, which would otherwise record
    that person as the invitee.
    """
    return normalize_str(invitation.email).lower() == normalize_str(email).lower()


def reconcile_account_invitation_for_username(
    invitation: AccountInvitation,
    username: str,
    now: datetime,
) -> None:
    normalized_username = str(username or "").strip().lower()
    if not normalized_username:
        return

    persist_non_org_invitation_acceptance(
        invitation=invitation,
        matched_usernames=[normalized_username],
        actor_username=normalized_username,
        now=now,
        accepted_username=normalized_username,
        merge_matched_usernames=True,
    )
