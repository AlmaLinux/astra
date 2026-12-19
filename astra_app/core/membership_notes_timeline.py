from datetime import timedelta
from typing import Literal, NotRequired, TypedDict

from django.conf import settings
from django.utils.html import escape, format_html, format_html_join
from django.utils.safestring import SafeString, mark_safe
from markdownify.templatetags.markdownify import markdownify as render_markdown
from post_office.models import Email

from core.membership_notes import CUSTOS
from core.models import Note


class TimelineEntry(TypedDict):
    """One bubble on the notes timeline: a recorded action or a message."""

    kind: Literal["action", "message"]
    note: Note
    is_self: bool
    is_custos: bool
    membership_request_id: int | None
    # Actions only.
    request_resubmitted_diff_rows: NotRequired[list[dict[str, str]]]
    # Messages only.
    rendered_content: NotRequired[str]


class TimelineGroup(TypedDict):
    """Consecutive timeline entries by one author, shown under a single header."""

    username: str
    is_self: bool
    membership_request_id: int | None
    header_entry: TimelineEntry
    entries: list[TimelineEntry]


_MIRROR_VALIDATION_NOTE_HEADER = "Mirror validation summary"
_MIRROR_VALIDATION_BOLD_LABELS = {
    "Domain responds",
    "Mirror timestamp is current",
    "AlmaLinux mirror network registration",
    "GitHub pull request is valid",
}
_MEMBERSHIP_NOTE_MARKDOWN_SETTINGS = "membership_note"


def note_email_id(note: Note) -> int | None:
    """The post_office Email a 'contacted' note records; every writer stores its pk as an int."""
    email_id = note.action.get("email_id") if isinstance(note.action, dict) else None
    return email_id if isinstance(email_id, int) else None


def _split_emails(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return []


def contacted_emails_for_notes(notes: list[Note]) -> dict[int, dict[str, object]]:
    """The emails the notes record, keyed by Email pk, as the notes API sends them."""
    email_ids = {email_id for note in notes if (email_id := note_email_id(note)) is not None}
    if not email_ids:
        return {}

    contacted_emails: dict[int, dict[str, object]] = {}
    for email in Email.objects.filter(pk__in=email_ids).prefetch_related("logs"):
        headers = email.headers if isinstance(email.headers, dict) else {}
        logs = sorted(email.logs.all(), key=lambda log: (log.date, log.pk))
        contacted_emails[email.id] = {
            "email_id": email.id,
            "from_email": email.from_email,
            "to": _split_emails(email.to),
            "cc": _split_emails(email.cc),
            "bcc": _split_emails(email.bcc),
            "reply_to": str(headers.get("Reply-To") or "").strip(),
            "headers": [
                [str(k), str(v)]
                for k, v in headers.items()
                if str(k).strip().lower() != "reply-to" and str(v).strip()
            ],
            "subject": email.subject,
            "html": email.html_message,
            "text": email.message,
            # post_office status codes; the UI names them.
            "recipient_delivery_status": email.recipient_delivery_status,
            "logs": [
                {
                    "date": log.date.isoformat(),
                    "status": log.status,
                    "message": log.message,
                    "exception_type": log.exception_type,
                }
                for log in logs
            ],
        }
    return contacted_emails


def _render_membership_note_markdown(content: str) -> SafeString:
    # Escape first so markdown syntax is supported without trusting inline HTML.
    rendered = render_markdown(escape(content), custom_settings=_MEMBERSHIP_NOTE_MARKDOWN_SETTINGS)
    if rendered.startswith("<p>") and rendered.endswith("</p>"):
        inner = rendered.removeprefix("<p>").removesuffix("</p>")
        if "<p>" not in inner and "</p>" not in inner:
            return mark_safe(inner)
    return rendered


def _render_note_content(note: Note) -> SafeString | str:
    # The API sends this as `rendered_html`, a sanctioned exception to "data only" (AGENTS.md "APIs"):
    # every path here escapes user text first, so the Vue may show it with `v-html` and the markdown
    # renderer stays server-side only.
    content = "" if note.content is None else str(note.content)
    if note.username != CUSTOS or not content.startswith(_MIRROR_VALIDATION_NOTE_HEADER):
        return _render_membership_note_markdown(content)

    rendered_lines: list[SafeString] = []
    for line in content.splitlines():
        label, separator, value = line.partition(": ")
        if separator and label in _MIRROR_VALIDATION_BOLD_LABELS and value:
            rendered_lines.append(format_html("{}: <strong>{}</strong>", label, value))
            continue
        rendered_lines.append(format_html("{}", line))

    return format_html_join(mark_safe("<br>"), "{}", ((line,) for line in rendered_lines))


def _normalize_response_snapshot(snapshot: object) -> list[dict[str, str]]:
    if not isinstance(snapshot, list):
        return []

    normalized: list[dict[str, str]] = []
    for row in snapshot:
        if not isinstance(row, dict):
            continue

        normalized_row: dict[str, str] = {}
        for key, value in row.items():
            question = str(key).strip()
            if not question:
                continue
            normalized_row[question] = "" if value is None else str(value)

        if normalized_row:
            normalized.append(normalized_row)

    return normalized


def _old_responses_snapshot_from_action(action: object) -> list[dict[str, str]] | None:
    if not isinstance(action, dict):
        return None
    if "old_responses" not in action:
        return None
    return _normalize_response_snapshot(action.get("old_responses"))


def _response_snapshot_value_map(snapshot: list[dict[str, str]]) -> tuple[list[str], dict[str, str]]:
    order: list[str] = []
    values_by_question: dict[str, str] = {}
    for row in snapshot:
        for question, value in row.items():
            if question not in values_by_question:
                order.append(question)
            values_by_question[question] = value
    return order, values_by_question


def _request_resubmitted_diff_rows(
    *,
    old_snapshot: list[dict[str, str]],
    new_snapshot: list[dict[str, str]],
) -> list[dict[str, str]]:
    old_order, old_values = _response_snapshot_value_map(old_snapshot)
    new_order, new_values = _response_snapshot_value_map(new_snapshot)

    merged_order = old_order + [question for question in new_order if question not in old_values]
    rows: list[dict[str, str]] = []
    for question in merged_order:
        old_value = old_values.get(question, "")
        new_value = new_values.get(question, "")
        if old_value == new_value:
            continue
        rows.append(
            {
                "question": question,
                "old_value": old_value,
                "new_value": new_value,
            }
        )
    return rows


def _request_resubmitted_new_snapshots_by_note_id(
    notes: list[Note],
    *,
    current_responses_by_request_id: dict[int, list[dict[str, str]]],
) -> dict[int, list[dict[str, str]]]:
    notes_by_request_id: dict[int, list[Note]] = {}
    for note in notes:
        if note.membership_request_id is None:
            continue
        action = note.action
        if not isinstance(action, dict):
            continue
        if action.get("type") != "request_resubmitted":
            continue
        if _old_responses_snapshot_from_action(action) is None:
            continue
        notes_by_request_id.setdefault(int(note.membership_request_id), []).append(note)

    snapshots_by_note_id: dict[int, list[dict[str, str]]] = {}
    for membership_request_id, request_notes in notes_by_request_id.items():
        for index, note in enumerate(request_notes):
            if note.pk is None:
                continue

            next_note = request_notes[index + 1] if index + 1 < len(request_notes) else None
            if next_note is not None:
                next_snapshot = _old_responses_snapshot_from_action(next_note.action)
                if next_snapshot is None:
                    continue
                snapshots_by_note_id[int(note.pk)] = next_snapshot
                continue

            snapshots_by_note_id[int(note.pk)] = current_responses_by_request_id.get(membership_request_id, [])

    return snapshots_by_note_id


def _timeline_entries_for_notes(
    notes: list[Note],
    *,
    current_username: str,
    request_resubmitted_new_snapshots_by_note_id: dict[int, list[dict[str, str]]],
) -> list[TimelineEntry]:
    entries: list[TimelineEntry] = []
    for n in notes:
        is_self = bool(current_username) and n.username == current_username.lower()
        is_custos = n.username == CUSTOS

        if isinstance(n.action, dict) and n.action:
            action = n.action
            entry: TimelineEntry = {
                "kind": "action",
                "note": n,
                "is_self": is_self,
                "is_custos": is_custos,
                "membership_request_id": n.membership_request_id,
            }

            if (
                settings.MEMBERSHIP_NOTES_RESUBMITTED_DIFFS_ENABLED
                and action.get("type") == "request_resubmitted"
                and n.pk is not None
            ):
                old_snapshot = _old_responses_snapshot_from_action(action)
                new_snapshot = request_resubmitted_new_snapshots_by_note_id.get(int(n.pk))
                if old_snapshot is not None and new_snapshot is not None:
                    diff_rows = _request_resubmitted_diff_rows(
                        old_snapshot=old_snapshot,
                        new_snapshot=new_snapshot,
                    )
                    if diff_rows:
                        entry["request_resubmitted_diff_rows"] = diff_rows

            entries.append(entry)

        if n.content is not None and n.content.strip() != "":
            entries.append(
                {
                    "kind": "message",
                    "note": n,
                    "rendered_content": _render_note_content(n),
                    "is_self": is_self,
                    "is_custos": is_custos,
                    "membership_request_id": n.membership_request_id,
                }
            )

    return entries


def _group_timeline_entries(entries: list[TimelineEntry]) -> list[TimelineGroup]:
    """Group consecutive entries by the same author within a short time window.

    This is purely a presentation concern: it reduces repeated avatars + headers
    when someone performs several actions in quick succession.

    Grouping rules:
    - Only consecutive entries are eligible.
    - Same author (note.username, case-insensitive) and same alignment (is_self).
    - If membership_request_id is present (aggregate views), it must match.
    - Timestamps must be within 60 seconds of the previous entry.
    """

    max_gap = timedelta(seconds=60)
    groups: list[TimelineGroup] = []

    current: TimelineGroup | None = None
    last_ts = None

    for entry in entries:
        note: Note = entry["note"]
        username = note.username
        is_self = entry["is_self"]
        mr_id = entry["membership_request_id"]

        ts = note.timestamp

        if current is None:
            current = {
                "username": username,
                "is_self": is_self,
                "membership_request_id": mr_id,
                "header_entry": entry,
                "entries": [entry],
            }
            last_ts = ts
            continue

        same_author = current["username"] == username
        same_side = current["is_self"] == is_self
        same_request = current["membership_request_id"] == mr_id
        within_gap = (ts - last_ts) <= max_gap if last_ts is not None else False

        if same_author and same_side and same_request and within_gap:
            current["entries"].append(entry)
            last_ts = ts
        else:
            groups.append(current)
            current = {
                "username": username,
                "is_self": is_self,
                "membership_request_id": mr_id,
                "header_entry": entry,
                "entries": [entry],
            }
            last_ts = ts

    if current is not None:
        groups.append(current)

    return groups
