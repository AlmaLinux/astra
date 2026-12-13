from collections.abc import Iterable
from typing import Any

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

        last_vote_by_user[note.username.lower()] = value_norm

    return last_vote_by_user
