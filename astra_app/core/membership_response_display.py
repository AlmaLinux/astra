from urllib.parse import urlsplit

from django.utils.html import Urlizer, urlizer

from core.forms_membership import MembershipRequestForm
from core.membership_response_normalization import normalize_membership_request_responses
from core.models import MembershipRequest


def _is_http_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and bool(parts.netloc)


def _text_segments(text: str) -> list[dict[str, str]]:
    """*text* with the http(s) addresses written in it as links; the rest as it stands."""
    segments: list[dict[str, str]] = []
    plain = ""
    for word in Urlizer.word_split_re.split(text):
        # Splits off the punctuation around an address, keeping a bracket that belongs to it.
        lead, middle, trail = urlizer.trim_punctuation(word)
        if not (middle.lower().startswith(("http://", "https://")) and _is_http_url(middle)):
            plain += word
            continue
        if plain + lead:
            segments.append({"kind": "text", "text": plain + lead})
        segments.append({"kind": "link", "text": middle, "url": middle})
        plain = trail
    if plain or not segments:
        segments.append({"kind": "text", "text": plain})
    return segments


def membership_response_segments(value: object, question: object) -> list[dict[str, str]]:
    raw_value = str(value or "").strip()
    question_name = str(question or "").strip()
    spec = MembershipRequestForm._question_spec_by_name().get(question_name)
    if spec is None or spec.answer_kind.value != "url":
        return _text_segments(raw_value)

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
