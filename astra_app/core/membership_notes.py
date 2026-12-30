import datetime
from collections.abc import Iterable
from typing import Any

from django.db.models import QuerySet

from core.models import MembershipRequest, Note

# Internal username used for system-authored membership-request notes.
CUSTOS: str = "-"


def add_note(
    *,
    membership_request: MembershipRequest,
    username: str,
    content: str | None = None,
    action: dict[str, Any] | None = None,
) -> Note:
    """Create and persist a validated Note.

    This centralizes normalization + validation (e.g. content/action presence).
    """

    note = Note(
        membership_request=membership_request,
        username=username,
        content=content,
        action=action,
    )
    note.full_clean()
    note.save()
    return note


def round_notes(membership_request: MembershipRequest, *, since: datetime.datetime) -> QuerySet[Note]:
    """The notes of one round of a request: what followed the question or decision made at *since*."""
    return membership_request.notes.filter(timestamp__gte=since)


def committee_wrote_email(notes: QuerySet[Note], *, action_type: str) -> bool:
    """Whether the decision's action was taken without its standard email, for the committee to write one."""
    return notes.filter(action__type=action_type, action__custom_email=True).exists()


def contacted_note(notes: QuerySet[Note], *, kind: str) -> Note | None:
    """The note of the first email of *kind* that went out."""
    return notes.filter(action__type="contacted", action__kind=kind).order_by("timestamp", "pk").first()


def last_votes(notes: Iterable[Note]) -> dict[str, str]:
    """Return each reviewer's latest normalized vote keyed by lowercase username."""

    ordered = sorted(
        notes,
        key=lambda n: (
            n.timestamp,
            0 if n.pk is None else int(n.pk),
        ),
    )

    last_vote_by_user: dict[str, str] = {}
    for note in ordered:
        action = note.action
        if not isinstance(action, dict):
            continue
        if action.get("type") != "vote":
            continue

        value = action.get("value")
        if not isinstance(value, str):
            continue

        value_norm = value.strip().lower()
        if value_norm not in {"approve", "disapprove"}:
            continue

        if not note.username:
            continue

        last_vote_by_user[note.username] = value_norm

    return last_vote_by_user
