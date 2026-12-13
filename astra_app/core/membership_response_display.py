from urllib.parse import urlsplit

from core.forms_membership import MembershipRequestForm
from core.membership_response_normalization import normalize_membership_request_responses
from core.models import MembershipRequest


def _is_http_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and bool(parts.netloc)


def membership_response_segments(value: object, question: object) -> list[dict[str, str]]:
    raw_value = str(value or "").strip()
    if not raw_value:
        return []

    question_name = str(question or "").strip()
    spec = MembershipRequestForm._question_spec_by_name().get(question_name)
    if spec is None or spec.answer_kind.value != "url":
        return [{"kind": "text", "text": raw_value}]

    href = raw_value
    # Older stored responses hold bare domains; link them as https.
    if "://" not in href:
        href = f"https://{href}"

    if not _is_http_url(href):
        return [{"kind": "text", "text": raw_value}]

    return [{"kind": "link", "text": raw_value, "url": href}]


def membership_request_response_items(membership_request: MembershipRequest) -> list[dict[str, object]]:
    """A request's answers as every surface shows them: canonical questions, blank answers dropped."""
    normalized = normalize_membership_request_responses(responses=membership_request.responses)
    return [
        {"question": question, "answer_text": answer, "segments": membership_response_segments(answer, question)}
        for question, answer in normalized.entries
    ]
