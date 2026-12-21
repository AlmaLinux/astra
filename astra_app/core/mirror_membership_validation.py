import contextlib
import datetime
import hashlib
import json
import logging
import re
import socket
import threading
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit, urlunsplit

import requests
import urllib3
from django.db import transaction
from django.utils import timezone

from core.forms_membership import (
    ADDITIONAL_INFORMATION_QUESTION,
    MembershipRequestForm,
    _AnswerKind,
    _QuestionSpec,
    http_url_authority_error,
)
from core.membership_constants import MembershipCategoryCode
from core.membership_notes import CUSTOS, add_note
from core.membership_response_normalization import normalize_membership_request_responses
from core.models import MembershipRequest, MembershipType, MirrorMembershipValidation
from core.public_address import (
    MalformedHostError,
    UnreachableHostError,
    UnsafeAddressError,
    resolve_public_ip_addresses,
)
from core.text import normalize_str

_HTTP_TIMEOUT_SECONDS = 5
# Wall-clock limit for one fetch of a mirror applicant's server, whatever its pace; the timeout
# above only bounds each socket operation.
_FETCH_DEADLINE_SECONDS = 15
# Time the hourly command spends on validations before leaving the rest for the next run, so a
# queue of slow servers cannot keep election automation (which runs after it) waiting.
RUN_BUDGET_SECONDS = 300
_MAX_ATTEMPTS = 3
_CLAIM_LEASE = datetime.timedelta(minutes=5)
_MIRROR_STALE_AFTER = datetime.timedelta(hours=24)
_TIMESTAMP_CONTENT_READ_LIMIT_BYTES = 256
_GITHUB_DIFF_READ_LIMIT_BYTES = 2 * 1024 * 1024
_TIMESTAMP_FILENAME = "TIME"
_TIMESTAMP_PATH_PREFIXES = (
    "/almalinux",
    "/almalinux-kitten",
    "/alma",
)
_RETRY_BACKOFF_SCHEDULE = (
    datetime.timedelta(minutes=5),
    datetime.timedelta(minutes=15),
    datetime.timedelta(hours=1),
)
_ALLOWED_SCHEMES = {"http", "https"}
_NON_HTTP_URL_SCHEME_PREFIXES = {"data", "file", "ftp", "javascript", "mailto", "ssh", "tel"}
_GITHUB_HOSTS = {"github.com", "www.github.com"}
_GITHUB_RETRYABLE_STATUS_CODES = {403, 429, 500, 502, 503, 504}
_NOTE_SUCCESS_STATUSES = {"reachable", "up_to_date", "found", "registered", "valid", "commit"}
_NOTE_UNKNOWN_STATUSES = {
    "not_checked",
    "retryable_failure",
    "retryable_upstream_failure",
    "unknown",
}
_CLOSED_MEMBERSHIP_REQUEST_STATUSES = {
    MembershipRequest.Status.approved,
    MembershipRequest.Status.rejected,
    MembershipRequest.Status.ignored,
    MembershipRequest.Status.rescinded,
}

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MirrorRequestAnswers:
    domain_url: str
    pull_request_url: str
    additional_info: str

    def as_dict(self) -> dict[str, str]:
        return {
            "domain_url": self.domain_url,
            "pull_request_url": self.pull_request_url,
            "additional_info": self.additional_info,
        }


@dataclass(frozen=True, slots=True)
class ValidationOutcome:
    overall_status: str
    result: dict[str, object]
    should_retry: bool


@dataclass(frozen=True, slots=True)
class ValidationFinalizationPreview:
    status: str
    answer_fingerprint: str
    attempt_count: int
    next_run_at: datetime.datetime
    result: dict[str, object]
    note_content: str | None
    note_fingerprint: str | None


class MirrorValidationError(RuntimeError):
    def __init__(self, *, category: str) -> None:
        super().__init__(category)
        self.category = category


class UnsafeMirrorTargetError(MirrorValidationError):
    pass


class MalformedMirrorAnswerError(MirrorValidationError):
    pass


class InaccessibleMirrorTargetError(MirrorValidationError):
    pass


class GitHubValidationMalformedError(MirrorValidationError):
    pass


class GitHubValidationWrongRepoError(MirrorValidationError):
    pass


class _FetchDeadline:
    """Bounds one fetch (connect, headers and body) in wall-clock time.

    urllib3's timeout limits each socket operation, so a server sending one byte every few seconds
    never trips it. When the deadline passes, the fetch's sockets are shut down, which makes the
    blocked read fail as a connection error.
    """

    def __init__(self, seconds: float) -> None:
        self.expired = False
        self._connections: list[urllib3.connection.HTTPConnection] = []
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def track(self, pool: urllib3.connectionpool.HTTPConnectionPool) -> None:
        """Remember the connections `pool` opens, so expiry can reach their sockets."""
        open_connection = pool._new_conn

        def tracked_new_conn() -> urllib3.connection.HTTPConnection:
            connection = open_connection()
            self._connections.append(connection)
            return connection

        pool._new_conn = tracked_new_conn  # type: ignore[method-assign]  # urllib3 has no hook for this

    def _expire(self) -> None:
        self.expired = True
        for connection in self._connections:
            if connection.sock is not None:
                with contextlib.suppress(OSError):
                    connection.sock.shutdown(socket.SHUT_RDWR)

    def cancel(self) -> None:
        self._timer.cancel()

    def timeout_error(self, exc: Exception) -> requests.exceptions.RequestException:
        """`exc` as the retryable error it is when the deadline caused it."""
        if self.expired:
            return requests.exceptions.Timeout("fetch deadline exceeded")
        return _coerce_transport_exception(exc)


class _BoundHTTPResponse:
    def __init__(
        self,
        *,
        response: urllib3.response.BaseHTTPResponse,
        pool: urllib3.connectionpool.HTTPConnectionPool,
        deadline: _FetchDeadline | None = None,
    ) -> None:
        self._response = response
        self._pool = pool
        self._deadline = deadline
        self.status_code = int(response.status)

    def close(self) -> None:
        if self._deadline is not None:
            self._deadline.cancel()
        try:
            self._response.close()
        finally:
            self._pool.close()

    def read(self, amt: int | None = None, decode_content: bool = False) -> bytes:
        try:
            data = self._response.read(amt, decode_content=decode_content)
            if self._deadline is not None and self._deadline.expired:
                # A shut-down socket can end the body early without an error; the data is partial.
                raise self._deadline.timeout_error(OSError("fetch deadline exceeded"))
            return data
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            # The mirror controls the body, so a bogus Content-Encoding or a stalled read
            # must surface as a retryable request error, not escape the validation run.
            if self._deadline is not None:
                raise self._deadline.timeout_error(exc) from exc
            raise _coerce_transport_exception(exc) from exc


def is_mirror_membership_request(membership_request: MembershipRequest) -> bool:
    return membership_request.membership_type.category_id == MembershipCategoryCode.mirror


def mirror_request_answers(membership_request: MembershipRequest) -> MirrorRequestAnswers | None:
    return mirror_request_answers_from_responses(
        membership_type=membership_request.membership_type,
        responses=membership_request.responses,
    )


def mirror_request_answers_from_responses(
    *,
    membership_type: MembershipType,
    responses: list[dict[str, str]] | None,
) -> MirrorRequestAnswers | None:
    if membership_type.category_id != MembershipCategoryCode.mirror:
        return None

    normalized_responses = normalize_membership_request_responses(responses=responses)
    response_by_name = normalized_responses.as_response_map()
    specs = MembershipRequestForm.question_specs_for_membership_type(membership_type)

    answers: dict[str, str] = {}
    for spec in specs:
        answers[spec.name] = _normalize_answer(spec=spec, value=response_by_name.get(spec.name, ""))

    return MirrorRequestAnswers(
        domain_url=answers.get("Domain", ""),
        pull_request_url=answers.get("Pull request", ""),
        additional_info=answers.get(ADDITIONAL_INFORMATION_QUESTION, ""),
    )


def mirror_answers_fingerprint(answers: MirrorRequestAnswers) -> str:
    return _sha256_hexdigest(json.dumps(answers.as_dict(), sort_keys=True, separators=(",", ":")))


@transaction.atomic
def schedule_mirror_membership_validation(*, membership_request: MembershipRequest) -> MirrorMembershipValidation | None:
    answers = mirror_request_answers(membership_request)
    if answers is None:
        return None

    now = timezone.now()
    fingerprint = mirror_answers_fingerprint(answers)
    validation, created = MirrorMembershipValidation.objects.select_for_update().get_or_create(
        membership_request=membership_request,
        defaults={
            "status": MirrorMembershipValidation.Status.pending,
            "answer_fingerprint": fingerprint,
            "next_run_at": now,
        },
    )
    if created:
        return validation

    changed_answers = validation.answer_fingerprint != fingerprint
    retryable_pending = validation.status == MirrorMembershipValidation.Status.failed_retryable
    running_expired = (
        validation.status == MirrorMembershipValidation.Status.running
        and validation.claim_expires_at is not None
        and validation.claim_expires_at <= now
    )

    if not changed_answers and not retryable_pending and not running_expired:
        return validation

    validation.status = MirrorMembershipValidation.Status.pending
    validation.answer_fingerprint = fingerprint
    validation.result = {}
    validation.attempt_count = 0
    validation.last_attempt_at = None
    validation.next_run_at = now
    validation.claimed_at = None
    validation.claim_expires_at = None
    validation.noted_result_fingerprint = ""
    validation.noted_at = None
    validation.save(
        update_fields=[
            "status",
            "answer_fingerprint",
            "result",
            "attempt_count",
            "last_attempt_at",
            "next_run_at",
            "claimed_at",
            "claim_expires_at",
            "noted_result_fingerprint",
            "noted_at",
        ]
    )
    return validation


def eligible_validation_queryset(*, now: datetime.datetime, force: bool) -> object:
    from django.db.models import Q

    status_filter = Q(status__in=[MirrorMembershipValidation.Status.pending, MirrorMembershipValidation.Status.failed_retryable])
    if force:
        due_filter = status_filter
    else:
        due_filter = status_filter & Q(next_run_at__lte=now)

    closed_requests = Q(membership_request__status__in=_CLOSED_MEMBERSHIP_REQUEST_STATUSES)
    expired_running = Q(status=MirrorMembershipValidation.Status.running, claim_expires_at__lte=now)
    return MirrorMembershipValidation.objects.filter(closed_requests | due_filter | expired_running)


@transaction.atomic
def claim_next_validation(*, now: datetime.datetime, force: bool) -> tuple[MirrorMembershipValidation, bool] | None:
    queryset = eligible_validation_queryset(now=now, force=force).select_for_update(skip_locked=True).order_by(
        "next_run_at",
        "pk",
    )
    validation = queryset.first()
    if validation is None:
        return None

    reclaimed = validation.status == MirrorMembershipValidation.Status.running
    validation.status = MirrorMembershipValidation.Status.running
    validation.claimed_at = now
    validation.claim_expires_at = now + _CLAIM_LEASE
    validation.save(update_fields=["status", "claimed_at", "claim_expires_at"])
    return validation, reclaimed


def dry_run_validations(*, now: datetime.datetime, force: bool) -> list[MirrorMembershipValidation]:
    return list(eligible_validation_queryset(now=now, force=force).order_by("next_run_at", "pk"))


@transaction.atomic
def claim_validation_for_request(
    *,
    membership_request: MembershipRequest,
    now: datetime.datetime,
) -> MirrorMembershipValidation:
    answers = mirror_request_answers(membership_request)
    answer_fingerprint = ""
    if answers is not None:
        answer_fingerprint = mirror_answers_fingerprint(answers)

    validation, _created = MirrorMembershipValidation.objects.select_for_update().get_or_create(
        membership_request=membership_request,
        defaults={
            "status": MirrorMembershipValidation.Status.pending,
            "answer_fingerprint": answer_fingerprint,
            "next_run_at": now,
        },
    )

    validation.status = MirrorMembershipValidation.Status.running
    validation.answer_fingerprint = answer_fingerprint
    validation.claimed_at = now
    validation.claim_expires_at = now + _CLAIM_LEASE
    validation.next_run_at = now
    validation.save(
        update_fields=[
            "status",
            "answer_fingerprint",
            "claimed_at",
            "claim_expires_at",
            "next_run_at",
        ]
    )
    return validation


def run_validation(*, membership_request: MembershipRequest) -> ValidationOutcome:
    if membership_request.status in _CLOSED_MEMBERSHIP_REQUEST_STATUSES:
        result = {
            "domain": {"status": "not_checked", "detail": "request closed before validation"},
            "timestamp": {"status": "not_checked", "detail": "request closed before validation"},
            "almalinux_mirror_network": {"status": "not_checked", "detail": "request closed before validation"},
            "github": {"status": "not_checked", "detail": "request closed before validation"},
        }
        return ValidationOutcome(
            overall_status=MirrorMembershipValidation.Status.skipped,
            result=result,
            should_retry=False,
        )

    answers = mirror_request_answers(membership_request)
    if answers is None:
        result = {
            "domain": {"status": "not_checked", "detail": "request is not a mirror membership"},
            "timestamp": {"status": "not_checked", "detail": "request is not a mirror membership"},
            "almalinux_mirror_network": {"status": "not_checked", "detail": "request is not a mirror membership"},
            "github": {"status": "not_checked", "detail": "request is not a mirror membership"},
        }
        return ValidationOutcome(
            overall_status=MirrorMembershipValidation.Status.skipped,
            result=result,
            should_retry=False,
        )

    domain_result = _validate_domain(answers.domain_url)
    if domain_result["status"] == "reachable":
        timestamp_result = _validate_timestamp_files(answers.domain_url)
        almalinux_mirror_network_result = _validate_almalinux_mirror_network_registration(answers.domain_url)
    else:
        timestamp_result = {
            "status": "not_checked",
            "detail": f"domain status was {domain_result['status']}",
            "checked_urls": [],
        }
        almalinux_mirror_network_result = {
            "status": "not_checked",
            "detail": f"domain status was {domain_result['status']}",
        }
    github_result = _validate_github_reference(
        answers.pull_request_url,
        expected_file_path=str(almalinux_mirror_network_result.get("expected_file_path") or "") or None,
    )
    sanitized_answers = answers.as_dict()
    sanitized_answers["domain_url"] = _sanitize_http_url_for_storage(answers.domain_url, keep_path=False)
    sanitized_answers["pull_request_url"] = _sanitize_github_url_for_storage(answers.pull_request_url)

    result = {
        "domain": domain_result,
        "timestamp": timestamp_result,
        "almalinux_mirror_network": almalinux_mirror_network_result,
        "github": github_result,
        "answers": sanitized_answers,
    }

    hard_terminal_failure = any(
        item.get("status")
        in {
            "unsafe_target",
            "malformed",
            "invalid_malformed",
            "invalid_wrong_repo",
            "invalid_not_found",
            "invalid_missing_expected_file",
        }
        for item in (domain_result, timestamp_result, almalinux_mirror_network_result, github_result)
    )
    retryable_failure = any(
        item.get("status") in {"retryable_failure", "retryable_upstream_failure"}
        for item in (domain_result, timestamp_result, almalinux_mirror_network_result, github_result)
    )
    soft_terminal_failure = any(
        item.get("status") in {"inaccessible", "not_found", "not_registered", "stale"}
        for item in (domain_result, timestamp_result, almalinux_mirror_network_result, github_result)
    )

    if hard_terminal_failure:
        return ValidationOutcome(
            overall_status=MirrorMembershipValidation.Status.failed_terminal,
            result=result,
            should_retry=False,
        )
    if retryable_failure:
        return ValidationOutcome(
            overall_status=MirrorMembershipValidation.Status.failed_retryable,
            result=result,
            should_retry=True,
        )
    if soft_terminal_failure:
        return ValidationOutcome(
            overall_status=MirrorMembershipValidation.Status.failed_terminal,
            result=result,
            should_retry=False,
        )
    return ValidationOutcome(
        overall_status=MirrorMembershipValidation.Status.completed,
        result=result,
        should_retry=False,
    )


@transaction.atomic
def finalize_validation(
    *,
    validation: MirrorMembershipValidation,
    outcome: ValidationOutcome,
    now: datetime.datetime,
) -> str | None:
    claimed_fingerprint = validation.answer_fingerprint
    claimed_at = validation.claimed_at
    try:
        current_validation = MirrorMembershipValidation.objects.select_for_update().select_related("membership_request").get(
            pk=validation.pk,
        )
    except MirrorMembershipValidation.DoesNotExist:
        return None

    # Resubmission can requeue the row while an older worker is still finishing.
    # Drop that stale outcome instead of attaching it to refreshed answers.
    if (
        current_validation.status != MirrorMembershipValidation.Status.running
        or current_validation.answer_fingerprint != claimed_fingerprint
        or current_validation.claimed_at != claimed_at
    ):
        validation.status = current_validation.status
        validation.answer_fingerprint = current_validation.answer_fingerprint
        validation.attempt_count = current_validation.attempt_count
        validation.result = current_validation.result
        validation.claimed_at = current_validation.claimed_at
        validation.claim_expires_at = current_validation.claim_expires_at
        return None

    validation = current_validation

    preview = preview_validation_finalization(
        validation=validation,
        outcome=outcome,
        now=now,
    )

    validation.status = preview.status
    validation.answer_fingerprint = preview.answer_fingerprint
    validation.attempt_count = preview.attempt_count
    validation.last_attempt_at = now
    validation.next_run_at = preview.next_run_at
    validation.claimed_at = None
    validation.claim_expires_at = None
    validation.result = preview.result

    if preview.note_content is not None and preview.note_fingerprint is not None:
        add_note(
            membership_request=validation.membership_request,
            username=CUSTOS,
            content=preview.note_content,
        )
        validation.noted_result_fingerprint = preview.note_fingerprint
        validation.noted_at = now

    validation.save(
        update_fields=[
            "status",
            "answer_fingerprint",
            "attempt_count",
            "last_attempt_at",
            "next_run_at",
            "claimed_at",
            "claim_expires_at",
            "result",
            "noted_result_fingerprint",
            "noted_at",
        ]
    )
    return preview.note_content


def preview_validation_finalization(
    *,
    validation: MirrorMembershipValidation,
    outcome: ValidationOutcome,
    now: datetime.datetime,
) -> ValidationFinalizationPreview:
    answers = mirror_request_answers(validation.membership_request)
    if answers is None:
        answer_fingerprint = ""
    else:
        answer_fingerprint = mirror_answers_fingerprint(answers)

    attempt_count = validation.attempt_count + 1
    result = outcome.result
    if outcome.overall_status == MirrorMembershipValidation.Status.failed_retryable:
        if attempt_count >= _MAX_ATTEMPTS:
            status = MirrorMembershipValidation.Status.failed_terminal
            next_run_at = now
            result = {
                **outcome.result,
                "retry_exhausted": True,
                "retry_exhausted_after": attempt_count,
            }
        else:
            status = MirrorMembershipValidation.Status.failed_retryable
            next_run_at = now + _retry_backoff_for_attempt(attempt_count)
    else:
        status = outcome.overall_status
        next_run_at = now

    note_content: str | None = None
    note_fingerprint: str | None = None
    if status in {
        MirrorMembershipValidation.Status.completed,
        MirrorMembershipValidation.Status.failed_terminal,
        MirrorMembershipValidation.Status.skipped,
    }:
        preview_validation = MirrorMembershipValidation(
            membership_request=validation.membership_request,
            status=status,
            attempt_count=attempt_count,
            result=result,
        )
        note_content = build_validation_note_content(validation=preview_validation)
        note_fingerprint = _sha256_hexdigest(f"{answer_fingerprint}\n{note_content}")
        if note_fingerprint == validation.noted_result_fingerprint:
            note_content = None
            note_fingerprint = None

    return ValidationFinalizationPreview(
        status=status,
        answer_fingerprint=answer_fingerprint,
        attempt_count=attempt_count,
        next_run_at=next_run_at,
        result=result,
        note_content=note_content,
        note_fingerprint=note_fingerprint,
    )


def build_validation_note_content(*, validation: MirrorMembershipValidation) -> str:
    result = validation.result or {}
    lines = ["Mirror validation summary"]
    for label, result_key, describe_result in (
        ("Domain responds", "domain", _describe_domain_result),
        ("Mirror timestamp is current", "timestamp", _describe_timestamp_result),
        (
            "AlmaLinux mirror network registration",
            "almalinux_mirror_network",
            _describe_almalinux_mirror_network_result,
        ),
        ("GitHub pull request is valid", "github", _describe_github_result),
    ):
        check_result = result.get(result_key, {})
        status = str(check_result.get("status") or "unknown")
        if status in _NOTE_SUCCESS_STATUSES:
            symbol = "✓"
        elif status in _NOTE_UNKNOWN_STATUSES:
            symbol = "?"
        else:
            symbol = "✗"
        lines.append(f"{label}: {symbol} {describe_result(check_result)}")
    if result.get("retry_exhausted"):
        lines.append(f"retry exhausted after {result.get('retry_exhausted_after', validation.attempt_count)} attempts.")
    return "\n".join(lines)


def build_validation_debug_lines(*, result: dict[str, object]) -> list[str]:
    domain_result = _debug_result_dict(result.get("domain"))
    timestamp_result = _debug_result_dict(result.get("timestamp"))
    mirror_network_result = _debug_result_dict(result.get("almalinux_mirror_network"))
    github_result = _debug_result_dict(result.get("github"))

    return [
        _build_debug_line(
            label="domain",
            target_label="target",
            target=_debug_string(domain_result.get("url")),
            status=_debug_status(domain_result),
            detail=_debug_detail(domain_result),
        ),
        _build_debug_line(
            label="mirror",
            target_label="targets",
            target=", ".join(_debug_list(timestamp_result.get("checked_urls"))),
            status=_debug_status(timestamp_result),
            detail=_debug_detail(timestamp_result),
        ),
        _build_debug_line(
            label="AlmaLinux mirror network",
            target_label="target",
            target=_debug_string(mirror_network_result.get("url")),
            status=_debug_status(mirror_network_result),
            detail=_debug_detail(mirror_network_result),
        ),
        _build_debug_line(
            label="GitHub",
            target_label="target",
            target=_debug_string(github_result.get("url")),
            extra_target_label="diff",
            extra_target=_debug_string(github_result.get("diff_url")),
            status=_debug_status(github_result),
            detail=_debug_detail(github_result),
        ),
    ]


def _normalize_answer(*, spec: _QuestionSpec, value: str) -> str:
    normalized = normalize_str(value)
    if not normalized:
        return ""
    if spec.answer_kind == _AnswerKind.url and spec.url_assume_scheme and "://" not in normalized:
        split = urlsplit(normalized)
        if split.scheme.lower() in _NON_HTTP_URL_SCHEME_PREFIXES and not split.netloc:
            return normalized
        return f"{spec.url_assume_scheme}://{normalized}"
    return normalized


def _validate_domain(url: str) -> dict[str, object]:
    normalized = ""
    sanitized_url = _sanitize_http_url_for_storage(url, keep_path=False)
    try:
        normalized = _normalize_http_url(url)
        sanitized_url = _sanitize_http_url_for_storage(normalized, keep_path=False)
        response = _bound_http_get(normalized)
    except UnsafeMirrorTargetError as exc:
        return {"status": "unsafe_target", "detail": exc.category, "url": sanitized_url}
    except MalformedMirrorAnswerError as exc:
        return {"status": "malformed", "detail": exc.category, "url": normalized or sanitized_url}
    except InaccessibleMirrorTargetError as exc:
        return {"status": "inaccessible", "detail": exc.category, "url": sanitized_url}
    except requests.exceptions.RequestException as exc:
        return {"status": "retryable_failure", "detail": _request_error_category(exc), "url": sanitized_url}

    try:
        return {
            "status": "reachable",
            "url": sanitized_url,
            "http_status": int(response.status_code),
        }
    finally:
        response.close()


def _validate_timestamp_files(url: str) -> dict[str, object]:
    try:
        normalized = _normalize_http_url(url)
    except MirrorValidationError as exc:
        return {"status": "not_checked", "detail": exc.category, "checked_urls": []}

    checked_urls: list[str] = []
    for candidate in _timestamp_candidate_urls(normalized):
        sanitized_candidate = _sanitize_timestamp_url_for_storage(candidate)
        try:
            response = _bound_http_get(candidate)
        except UnsafeMirrorTargetError as exc:
            return {
                "status": "unsafe_target",
                "detail": exc.category,
                "checked_urls": checked_urls,
            }
        except InaccessibleMirrorTargetError as exc:
            return {
                "status": "retryable_failure",
                "detail": exc.category,
                "checked_urls": checked_urls,
            }
        except requests.exceptions.RequestException as exc:
            return {
                "status": "retryable_failure",
                "detail": _request_error_category(exc),
                "checked_urls": checked_urls,
            }

        checked_urls.append(sanitized_candidate)
        try:
            if response.status_code == 200:
                timestamp_value = _parse_mirror_timestamp_value(
                    response.read(_TIMESTAMP_CONTENT_READ_LIMIT_BYTES, decode_content=True),
                )
                if timestamp_value is None:
                    continue

                age = timezone.now().astimezone(datetime.UTC) - timestamp_value
                return {
                    "status": "up_to_date" if age <= _MIRROR_STALE_AFTER else "stale",
                    "url": sanitized_candidate,
                    "http_status": int(response.status_code),
                    "timestamp": timestamp_value.isoformat(),
                    "age_hours": round(age.total_seconds() / 3600, 2),
                    "checked_urls": checked_urls,
                }
            if response.status_code in _GITHUB_RETRYABLE_STATUS_CODES:
                return {
                    "status": "retryable_failure",
                    "detail": f"timestamp_http_{response.status_code}",
                    "checked_urls": checked_urls,
                }
        except requests.exceptions.RequestException as exc:
            return {
                "status": "retryable_failure",
                "detail": _request_error_category(exc),
                "checked_urls": checked_urls,
            }
        finally:
            response.close()

    return {
        "status": "not_found",
        "detail": "timestamp files not found",
        "checked_urls": checked_urls,
    }


def _parse_mirror_timestamp_value(raw_value: bytes) -> datetime.datetime | None:
    text = raw_value.decode("utf-8", errors="replace").strip()
    if not text:
        return None

    try:
        parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is not None:
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=datetime.UTC)
        return parsed.astimezone(datetime.UTC)

    if text.isdigit():
        try:
            return datetime.datetime.fromtimestamp(int(text), tz=datetime.UTC)
        except (OverflowError, OSError, ValueError):
            return None

    for timestamp_format in ("%a %b %d %H:%M:%S UTC %Y", "%a %b %d %I:%M:%S %p UTC %Y"):
        try:
            parsed = datetime.datetime.strptime(text, timestamp_format)  # noqa: DTZ007  the literal "UTC" in the format is made explicit below
        except ValueError:
            continue
        return parsed.replace(tzinfo=datetime.UTC)
    return None


def _validate_github_reference(
    url: str,
    *,
    expected_file_path: str | None = None,
) -> dict[str, object]:
    sanitized_url = _sanitize_github_url_for_storage(url)
    normalized = sanitized_url
    expected_result: dict[str, object] = {}
    if expected_file_path:
        expected_result["expected_file_path"] = expected_file_path
    try:
        normalized, reference_kind = _normalize_github_reference(url)
        response = requests.get(
            normalized,
            allow_redirects=False,
            stream=True,
            timeout=_HTTP_TIMEOUT_SECONDS,
        )
    except GitHubValidationMalformedError as exc:
        return {"status": "invalid_malformed", "detail": exc.category, "url": sanitized_url}
    except GitHubValidationWrongRepoError as exc:
        return {"status": "invalid_wrong_repo", "detail": exc.category, "url": sanitized_url}
    except requests.exceptions.RequestException as exc:
        return {
            "status": "retryable_upstream_failure",
            "detail": _request_error_category(exc),
            "url": normalized,
            **expected_result,
        }

    try:
        if response.status_code == 200:
            base_result = {
                "status": reference_kind,
                "url": normalized,
                "http_status": int(response.status_code),
                **expected_result,
            }
            if not expected_file_path:
                return base_result

            diff_url = f"{normalized}.diff"
            try:
                diff_response = requests.get(
                    diff_url,
                    allow_redirects=True,
                    stream=True,
                    timeout=_HTTP_TIMEOUT_SECONDS,
                )
            except requests.exceptions.RequestException as exc:
                return {
                    "status": "retryable_upstream_failure",
                    "detail": _request_error_category(exc),
                    "url": normalized,
                    "diff_url": diff_url,
                    **expected_result,
                }

            try:
                if diff_response.status_code != 200:
                    return {
                        "status": "retryable_upstream_failure",
                        "detail": f"github_diff_http_{diff_response.status_code}",
                        "url": normalized,
                        "diff_url": diff_url,
                        "diff_http_status": int(diff_response.status_code),
                        **expected_result,
                    }

                diff_text = _read_bounded_text(diff_response, _GITHUB_DIFF_READ_LIMIT_BYTES)
                escaped_expected_file_path = re.escape(expected_file_path)
                matches_expected_file = re.search(
                    rf"(?m)^\+\+\+ b/{escaped_expected_file_path}$",
                    diff_text,
                ) is not None or re.search(
                    rf"(?m)^diff --git a/{escaped_expected_file_path} b/{escaped_expected_file_path}$",
                    diff_text,
                ) is not None
                if matches_expected_file:
                    return {
                        **base_result,
                        "expected_file_status": "matched",
                        "diff_url": diff_url,
                        "diff_http_status": int(diff_response.status_code),
                    }
                return {
                    "status": "invalid_missing_expected_file",
                    "url": normalized,
                    "http_status": int(response.status_code),
                    "expected_file_status": "missing",
                    "diff_url": diff_url,
                    "diff_http_status": int(diff_response.status_code),
                    **expected_result,
                }
            except requests.exceptions.RequestException as exc:
                return {
                    "status": "retryable_upstream_failure",
                    "detail": _request_error_category(exc),
                    "url": normalized,
                    "diff_url": diff_url,
                    **expected_result,
                }
            finally:
                diff_response.close()

            return {
                **base_result,
            }
        if response.status_code == 404:
            return {
                "status": "invalid_not_found",
                "url": normalized,
                "http_status": int(response.status_code),
                **expected_result,
            }
        if response.status_code in _GITHUB_RETRYABLE_STATUS_CODES:
            return {
                "status": "retryable_upstream_failure",
                "url": normalized,
                "http_status": int(response.status_code),
                **expected_result,
            }
        return {
            "status": "invalid_malformed",
            "url": normalized,
            "http_status": int(response.status_code),
            **expected_result,
        }
    finally:
        response.close()


def _read_bounded_text(response: requests.Response, limit: int) -> str:
    """Read at most `limit` bytes of a streamed response so a huge body cannot exhaust memory."""
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_content(chunk_size=64 * 1024):
        chunks.append(chunk)
        size += len(chunk)
        if size >= limit:
            break
    return b"".join(chunks)[:limit].decode("utf-8", errors="replace")


def _validate_almalinux_mirror_network_registration(url: str) -> dict[str, object]:
    try:
        normalized = _normalize_http_url(url)
    except MirrorValidationError as exc:
        return {"status": "not_checked", "detail": exc.category}

    hostname = urlsplit(normalized).hostname
    if hostname is None:
        return {"status": "not_checked", "detail": "missing_hostname"}

    expected_file_path = f"mirrors.d/{hostname}.yml"
    lookup_url = f"https://raw.githubusercontent.com/AlmaLinux/mirrors/refs/heads/master/{expected_file_path}"
    try:
        response = requests.get(
            lookup_url,
            allow_redirects=False,
            stream=True,
            timeout=_HTTP_TIMEOUT_SECONDS,
        )
    except requests.exceptions.RequestException as exc:
        return {
            "status": "retryable_upstream_failure",
            "detail": _request_error_category(exc),
            "url": lookup_url,
            "expected_file_path": expected_file_path,
        }

    try:
        if response.status_code == 200:
            return {
                "status": "registered",
                "url": lookup_url,
                "http_status": int(response.status_code),
                "expected_file_path": expected_file_path,
            }
        if response.status_code == 404:
            return {
                "status": "not_registered",
                "url": lookup_url,
                "http_status": int(response.status_code),
                "expected_file_path": expected_file_path,
            }
        if response.status_code in _GITHUB_RETRYABLE_STATUS_CODES:
            return {
                "status": "retryable_upstream_failure",
                "url": lookup_url,
                "http_status": int(response.status_code),
                "expected_file_path": expected_file_path,
            }
        return {
            "status": "retryable_upstream_failure",
            "detail": f"github_http_{response.status_code}",
            "url": lookup_url,
            "http_status": int(response.status_code),
            "expected_file_path": expected_file_path,
        }
    finally:
        response.close()


def _normalize_http_url(url: str) -> str:
    split = urlsplit(normalize_str(url))
    if split.scheme not in _ALLOWED_SCHEMES or not split.netloc:
        raise MalformedMirrorAnswerError(category="invalid_http_url")
    authority_error = http_url_authority_error(split.geturl())
    if authority_error is not None:
        raise MalformedMirrorAnswerError(category=authority_error)
    return urlunsplit((split.scheme, _sanitized_authority(split), split.path.rstrip("/"), "", ""))


def _normalize_github_reference(url: str) -> tuple[str, str]:
    split = urlsplit(normalize_str(url))
    if split.scheme not in _ALLOWED_SCHEMES or split.hostname not in _GITHUB_HOSTS:
        raise GitHubValidationMalformedError(category="invalid_github_url")

    parts = [part for part in split.path.split("/") if part]
    if len(parts) < 4:
        raise GitHubValidationMalformedError(category="invalid_github_path")
    owner, repo, resource, identifier = parts[:4]
    if owner.lower() != "almalinux" or repo.lower() != "mirrors":
        raise GitHubValidationWrongRepoError(category="wrong_github_repo")
    if resource == "pull" and identifier.isdigit():
        return (urlunsplit(("https", "github.com", f"/{owner}/{repo}/pull/{identifier}", "", "")), "valid")
    if resource == "commit" and identifier:
        return (urlunsplit(("https", "github.com", f"/{owner}/{repo}/commit/{identifier}", "", "")), "commit")
    raise GitHubValidationMalformedError(category="invalid_github_reference")


def _resolve_mirror_addresses(url: str) -> tuple[str, ...]:
    """The public addresses of the mirror's host, the failure as the mirror error its checks branch on."""
    try:
        return resolve_public_ip_addresses(url)
    except UnsafeAddressError as exc:
        raise UnsafeMirrorTargetError(category=exc.category) from None
    except MalformedHostError as exc:
        raise MalformedMirrorAnswerError(category=exc.category) from None
    except UnreachableHostError as exc:
        raise InaccessibleMirrorTargetError(category=exc.category) from None


def _timestamp_candidate_urls(url: str) -> tuple[str, ...]:
    split = urlsplit(url)
    candidates: list[str] = []
    for prefix in ("",) + _TIMESTAMP_PATH_PREFIXES:
        candidate = _replace_path(split, _timestamp_candidate_path(prefix))
        if candidate not in candidates:
            candidates.append(candidate)
    return tuple(candidates)


def _timestamp_candidate_path(prefix: str) -> str:
    if prefix:
        return f"{prefix}/{_TIMESTAMP_FILENAME}"
    return f"/{_TIMESTAMP_FILENAME}"


def _replace_path(split: SplitResult, path: str) -> str:
    return urlunsplit((split.scheme, _sanitized_authority(split), path or "/", "", ""))


def _sanitize_http_url_for_storage(url: str, *, keep_path: bool = True) -> str:
    normalized = normalize_str(url)
    if not normalized:
        return ""
    split = urlsplit(normalized)
    if split.scheme not in _ALLOWED_SCHEMES or not split.netloc:
        return normalized

    path = split.path.rstrip("/") if keep_path else ""
    try:
        return urlunsplit((split.scheme, _sanitized_authority(split), path, "", ""))
    except MalformedMirrorAnswerError:
        hostname = split.hostname
        if hostname is None:
            return normalized

        authority = f"[{hostname}]" if ":" in hostname else hostname
        try:
            port = split.port
        except ValueError:
            port = None

        if port is not None:
            authority = f"{authority}:{port}"
        return urlunsplit((split.scheme, authority, path, "", ""))


def _sanitize_github_url_for_storage(url: str) -> str:
    normalized = normalize_str(url)
    if not normalized:
        return ""
    try:
        canonical_url, _reference_kind = _normalize_github_reference(normalized)
        return canonical_url
    except (GitHubValidationMalformedError, GitHubValidationWrongRepoError):
        return _sanitize_http_url_for_storage(normalized, keep_path=False)


def _sanitize_timestamp_url_for_storage(url: str) -> str:
    origin_url = _sanitize_http_url_for_storage(url, keep_path=False)
    if not origin_url:
        return origin_url

    normalized_path = urlsplit(normalize_str(url)).path.rstrip("/")
    for prefix in ("",) + _TIMESTAMP_PATH_PREFIXES:
        path = _timestamp_candidate_path(prefix)
        if normalized_path == path:
            return f"{origin_url}{path}"
    return origin_url


def _sanitized_authority(split: SplitResult) -> str:
    hostname = split.hostname
    if hostname is None:
        raise MalformedMirrorAnswerError(category="missing_hostname")

    try:
        port = split.port
    except ValueError as exc:
        raise MalformedMirrorAnswerError(category="invalid_http_url") from exc

    if ":" in hostname:
        authority = f"[{hostname}]"
    else:
        authority = hostname
    if port is None:
        return authority
    return f"{authority}:{port}"


def _describe_domain_result(result: dict[str, object]) -> str:
    status = str(result.get("status") or "unknown")
    if status == "reachable":
        return "reachable"
    if status == "unsafe_target":
        return f"unsafe target ({result.get('detail')})"
    if status == "inaccessible":
        return f"not reachable ({result.get('detail')})"
    if status == "retryable_failure":
        return f"retryable failure ({result.get('detail')})"
    if status == "not_checked":
        return str(result.get("detail") or "not checked")
    return f"invalid ({result.get('detail')})"


def _describe_timestamp_result(result: dict[str, object]) -> str:
    status = str(result.get("status") or "unknown")
    if status in {"up_to_date", "found"}:
        return "up-to-date"
    if status == "stale":
        return "stale"
    if status in {"not_found", "missing"}:
        return "not found"
    if status == "unsafe_target":
        return f"unsafe target ({result.get('detail')})"
    if status == "retryable_failure":
        return f"retryable failure ({result.get('detail')})"
    return str(result.get("detail") or "not checked")


def _bound_http_get(url: str) -> _BoundHTTPResponse:
    split = urlsplit(url)
    hostname = split.hostname
    if hostname is None:
        raise MalformedMirrorAnswerError(category="missing_hostname")

    addresses = _resolve_mirror_addresses(url)
    connect_host = addresses[0]
    pool = _build_bound_connection_pool(split=split, connect_host=connect_host)
    deadline = _FetchDeadline(_FETCH_DEADLINE_SECONDS)
    deadline.track(pool)
    try:
        response = pool.urlopen(
            "GET",
            _request_target(split),
            headers={"Host": _host_header(split)},
            redirect=False,
            preload_content=False,
            timeout=_HTTP_TIMEOUT_SECONDS,
            retries=False,
        )
    except Exception as exc:
        deadline.cancel()
        pool.close()
        if isinstance(exc, requests.exceptions.RequestException) and not deadline.expired:
            raise
        raise deadline.timeout_error(exc) from exc
    return _BoundHTTPResponse(response=response, pool=pool, deadline=deadline)


def _build_bound_connection_pool(
    *,
    split: SplitResult,
    connect_host: str,
) -> urllib3.connectionpool.HTTPConnectionPool:
    port = split.port or (443 if split.scheme == "https" else 80)
    if split.scheme == "https":
        hostname = split.hostname
        if hostname is None:
            raise MalformedMirrorAnswerError(category="missing_hostname")
        return urllib3.connectionpool.HTTPSConnectionPool(
            host=connect_host,
            port=port,
            cert_reqs="CERT_REQUIRED",
            ca_certs=requests.certs.where(),
            assert_hostname=hostname,
            server_hostname=hostname,
        )
    return urllib3.connectionpool.HTTPConnectionPool(host=connect_host, port=port)


def _host_header(split: SplitResult) -> str:
    hostname = split.hostname
    if hostname is None:
        raise MalformedMirrorAnswerError(category="missing_hostname")
    if split.port is None:
        return hostname
    default_port = 443 if split.scheme == "https" else 80
    if split.port == default_port:
        return hostname
    if ":" in hostname:
        return f"[{hostname}]:{split.port}"
    return f"{hostname}:{split.port}"


def _request_target(split: SplitResult) -> str:
    path = split.path or "/"
    if split.query:
        return f"{path}?{split.query}"
    return path


def _coerce_transport_exception(exc: Exception) -> requests.exceptions.RequestException:
    if isinstance(exc, requests.exceptions.RequestException):
        return exc
    if isinstance(exc, urllib3.exceptions.TimeoutError):
        return requests.exceptions.Timeout(str(exc))
    if isinstance(exc, urllib3.exceptions.HTTPError):
        return requests.exceptions.ConnectionError(str(exc))
    if isinstance(exc, OSError):
        return requests.exceptions.ConnectionError(str(exc))
    return requests.exceptions.RequestException(str(exc))


def _describe_github_result(result: dict[str, object]) -> str:
    status = str(result.get("status") or "unknown")
    expected_file_path = str(result.get("expected_file_path") or "")
    expected_file_status = str(result.get("expected_file_status") or "")
    if status == "valid":
        if expected_file_status == "matched" and expected_file_path:
            return f"valid; touches {expected_file_path}"
        return "valid"
    if status == "commit":
        if expected_file_status == "matched" and expected_file_path:
            return f"commit URL is valid; touches {expected_file_path}"
        return "commit URL is valid"
    if status == "invalid_missing_expected_file":
        if expected_file_path:
            return f"does not touch {expected_file_path}"
        return "does not touch expected mirror file"
    if status == "retryable_upstream_failure":
        retry_detail = result.get("detail") or result.get("http_status") or "unknown"
        return f"retryable upstream failure ({retry_detail})"
    if status == "invalid_wrong_repo":
        return "invalid wrong repo"
    if status == "invalid_not_found":
        return "not found"
    if status == "not_checked":
        return str(result.get("detail") or "not checked")
    return f"invalid ({result.get('detail')})"


def _describe_almalinux_mirror_network_result(result: dict[str, object]) -> str:
    status = str(result.get("status") or "unknown")
    if status == "registered":
        return "registered"
    if status == "not_registered":
        return "not registered"
    if status == "retryable_upstream_failure":
        return f"retryable upstream failure ({result.get('detail') or result.get('http_status')})"
    return str(result.get("detail") or "not checked")


def _retry_backoff_for_attempt(attempt_count: int) -> datetime.timedelta:
    if attempt_count <= 0:
        return _RETRY_BACKOFF_SCHEDULE[0]
    if attempt_count >= len(_RETRY_BACKOFF_SCHEDULE):
        return _RETRY_BACKOFF_SCHEDULE[-1]
    return _RETRY_BACKOFF_SCHEDULE[attempt_count - 1]


def _request_error_category(exc: Exception) -> str:
    if isinstance(exc, requests.exceptions.Timeout):
        return "timeout"
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "connection_error"
    if isinstance(exc, requests.exceptions.TooManyRedirects):
        return "redirect_blocked"
    if isinstance(exc, requests.exceptions.RequestException):
        return "request_error"
    return type(exc).__name__.lower()


def _build_debug_line(
    *,
    label: str,
    target_label: str,
    target: str,
    status: str,
    detail: str,
    extra_target_label: str = "",
    extra_target: str = "",
) -> str:
    line = f"debug: {label} {target_label}={target or 'none'}"
    if extra_target_label and extra_target:
        line = f"{line} {extra_target_label}={extra_target}"
    line = f"{line} result={status}"
    if detail:
        line = f"{line} detail={detail}"
    return line


def _debug_result_dict(result: object) -> dict[str, object]:
    if isinstance(result, dict):
        return result
    return {}


def _debug_status(result: dict[str, object]) -> str:
    return _debug_string(result.get("status")) or "unknown"


def _debug_detail(result: dict[str, object]) -> str:
    detail = _debug_string(result.get("detail"))
    if not detail or detail == _debug_status(result):
        return ""
    return detail


def _debug_string(value: object) -> str:
    return normalize_str(value)


def _debug_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in (_debug_string(entry) for entry in value) if item]


def _sha256_hexdigest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
