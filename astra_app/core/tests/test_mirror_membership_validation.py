import datetime
import socket
from collections.abc import Iterator
from typing import override
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
import urllib3
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from core import signals as astra_signals
from core.forms_membership import _AssumedSchemeURLField
from core.membership_notes import CUSTOS
from core.membership_request_workflow import record_membership_request_created, resubmit_membership_request
from core.mirror_membership_validation import (
    InaccessibleMirrorTargetError,
    UnsafeMirrorTargetError,
    ValidationOutcome,
    _parse_mirror_timestamp_value,
    _validate_domain,
    _validate_github_reference,
    _validate_timestamp_files,
    finalize_validation,
    mirror_answers_fingerprint,
    mirror_request_answers,
    mirror_request_answers_from_responses,
    run_validation,
    schedule_mirror_membership_validation,
)
from core.models import MembershipRequest, MembershipType, MirrorMembershipValidation, Note, Organization
from core.pinned_http import BoundHTTPResponse
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    make_freeipa_user,
    patch_freeipa_users,
)


class _FakeResponse:
    def __init__(self, *, status_code: int, body: bytes = b"") -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self._body = body

    @property
    def content(self) -> bytes:
        return self._body

    @property
    def text(self) -> str:
        return self._body.decode("utf-8", errors="replace")

    def read(self, amt: int | None = None, decode_content: bool = False) -> bytes:
        _ = decode_content
        if amt is None or amt < 0:
            return self._body
        return self._body[:amt]

    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start : start + chunk_size]

    def close(self) -> None:
        return None


class _FakeUrllib3Response:
    def __init__(self, *, status: int) -> None:
        self.status = status

    def close(self) -> None:
        return None


class MirrorMembershipValidationTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()
        ensure_membership_type("mirror")
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 1,
                "enabled": True,
            },
        )

        from core import mirror_membership_validation_receivers

        mirror_membership_validation_receivers.connect_mirror_membership_validation_receivers()
        self.mattermost_patch = patch("core.mattermost_webhooks.dispatch_mattermost_event", autospec=True)
        self.mattermost_patch.start()
        self.addCleanup(self.mattermost_patch.stop)
        self.enterContext(patch_freeipa_users(make_freeipa_user("alice", email="alice@example.org")))

    def _mirror_responses(
        self,
        *,
        domain: str = "https://mirror.example.org",
        pull_request: str = "https://github.com/AlmaLinux/mirrors/pull/123",
        additional_info: str = "Primary EU mirror",
    ) -> list[dict[str, str]]:
        return [
            {"Domain": domain},
            {"Pull request": pull_request},
            {"Additional information": additional_info},
        ]

    def _create_user_request(
        self,
        *,
        status: str = MembershipRequest.Status.pending,
        responses: list[dict[str, str]] | None = None,
        membership_type_id: str = "mirror",
    ) -> MembershipRequest:
        return MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id=membership_type_id,
            status=status,
            on_hold_at=timezone.now() if status == MembershipRequest.Status.on_hold else None,
            responses=responses or self._mirror_responses(),
        )

    def _create_org_request(
        self,
        *,
        status: str = MembershipRequest.Status.pending,
        responses: list[dict[str, str]] | None = None,
    ) -> MembershipRequest:
        organization = Organization.objects.create(name="Mirror Org", representative="alice")
        return MembershipRequest.objects.create(
            requested_username="",
            requested_organization=organization,
            membership_type_id="mirror",
            status=status,
            on_hold_at=timezone.now() if status == MembershipRequest.Status.on_hold else None,
            responses=responses or self._mirror_responses(),
        )

    def test_parse_mirror_timestamp_reads_what_mirrors_publish_and_nothing_else(self) -> None:
        expected = datetime.datetime(2026, 5, 17, 8, 0, 7, tzinfo=datetime.UTC)
        for raw, parsed in (
            (b"Sun May 17 08:00:07 AM UTC 2026\n", expected),
            (b"2026-05-17T08:00:07Z", expected),
            (b"2026-05-17 08:00:07", expected),
            (b"2026-05-17T10:00:07+02:00", expected),
            (str(int(expected.timestamp())).encode(), expected),
            (b" \n", None),
            (b"9" * 30, None),
            (b"<html>not a timestamp</html>", None),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(_parse_mirror_timestamp_value(raw), parsed)

    def _validate_over_the_network(
        self,
        *,
        answers: dict[str, object] | None = None,
        dns: list[object] | None = None,
        domain: str = "https://mirror.example.org",
        pull_request: str = "https://github.com/AlmaLinux/mirrors/pull/123",
    ) -> dict[str, dict[str, object]]:
        """Run the real checks against a healthy mirror, with *answers* replacing what a URL answers.

        Only name resolution and the two transports are stand-ins. *dns* gives the outcomes of the
        successive lookups; once used up, every name resolves to a public address.
        """
        network: dict[str, object] = {
            "https://mirror.example.org/": _FakeResponse(status_code=200),
            "https://mirror.example.org/TIME": _FakeResponse(
                status_code=200, body=self._alma_timestamp_text(age=datetime.timedelta(hours=1))
            ),
            self._mirror_network_lookup_url("mirror.example.org"): _FakeResponse(status_code=200),
            "https://github.com/AlmaLinux/mirrors/pull/123": _FakeResponse(status_code=200),
            "https://github.com/AlmaLinux/mirrors/pull/123.diff": _FakeResponse(
                status_code=200, body=b"+++ b/mirrors.d/mirror.example.org.yml\n"
            ),
        } | (answers or {})
        lookups = list(dns or [])

        def answer(url: str) -> _FakeResponse:
            response = network.get(url, _FakeResponse(status_code=404))
            if isinstance(response, Exception):
                raise response
            return response  # type: ignore[return-value]

        def getaddrinfo(host: str, port: int, **_kwargs: object) -> list[object]:
            outcome = lookups.pop(0) if lookups else "93.184.216.34"
            if isinstance(outcome, Exception):
                raise outcome
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (outcome, port))]

        def pinned(method: str, url: str, **_kwargs: object) -> _FakeResponse:
            # The bare domain is fetched without a trailing slash.
            return answer(url if urlsplit(url).path else f"{url}/")

        membership_request = self._create_user_request(
            responses=self._mirror_responses(domain=domain, pull_request=pull_request)
        )
        with (
            patch("core.public_address.socket.getaddrinfo", side_effect=getaddrinfo),
            patch("core.mirror_membership_validation.pinned_request", side_effect=pinned),
            patch("core.mirror_membership_validation.requests.get", side_effect=lambda url, **_kw: answer(url)),
        ):
            result = run_validation(membership_request=membership_request).result
        membership_request.delete()
        return result  # type: ignore[return-value]

    def test_each_kind_of_bad_answer_from_a_mirror_or_github_is_told_apart(self) -> None:
        network_url = self._mirror_network_lookup_url("mirror.example.org")
        time_url = "https://mirror.example.org/TIME"
        pull_url = "https://github.com/AlmaLinux/mirrors/pull/123"
        diff_url = f"{pull_url}.diff"
        timeout = requests.exceptions.ReadTimeout("slow")
        public = "93.184.216.34"
        dns_failure = socket.gaierror("no such host")
        cases: tuple[tuple[str, dict[str, object], str, str, str | None], ...] = (
            # label, what differs, check, status, detail
            ("unresolvable", {"dns": [dns_failure]}, "domain", "inaccessible", "dns_lookup_failed"),
            (
                "a name the resolver cannot encode",
                {"dns": [UnicodeError("label too long")]},
                "domain",
                "malformed",
                "invalid_hostname",
            ),
            ("resolves to nothing", {"dns": [socket.gaierror()]}, "timestamp", "not_checked", "domain status was inaccessible"),
            ("no domain given", {"domain": ""}, "domain", "malformed", "invalid_http_url"),
            ("no pull request given", {"pull_request": ""}, "github", "invalid_malformed", "invalid_github_url"),
            (
                "resolution lost after the first fetch",
                {"dns": [public, dns_failure]},
                "timestamp",
                "retryable_failure",
                "dns_lookup_failed",
            ),
            ("TIME times out", {"answers": {time_url: timeout}}, "timestamp", "retryable_failure", "timeout"),
            (
                "TIME is unavailable",
                {"answers": {time_url: _FakeResponse(status_code=503)}},
                "timestamp",
                "retryable_failure",
                "timestamp_http_503",
            ),
            (
                "pull request is gone",
                {"answers": {pull_url: _FakeResponse(status_code=404)}},
                "github",
                "invalid_not_found",
                None,
            ),
            (
                "GitHub is failing",
                {"answers": {pull_url: _FakeResponse(status_code=503)}},
                "github",
                "retryable_upstream_failure",
                None,
            ),
            # Redirects of the reference itself are not followed.
            (
                "pull request redirects",
                {"answers": {pull_url: _FakeResponse(status_code=302)}},
                "github",
                "invalid_malformed",
                None,
            ),
            (
                "diff is unavailable",
                {"answers": {diff_url: _FakeResponse(status_code=503)}},
                "github",
                "retryable_upstream_failure",
                "github_diff_http_503",
            ),
            (
                "diff redirects forever",
                {"answers": {diff_url: requests.exceptions.TooManyRedirects("loop")}},
                "github",
                "retryable_upstream_failure",
                "redirect_blocked",
            ),
            (
                "mirror list times out",
                {"answers": {network_url: timeout}},
                "almalinux_mirror_network",
                "retryable_upstream_failure",
                "timeout",
            ),
            (
                "mirror list is failing",
                {"answers": {network_url: _FakeResponse(status_code=503)}},
                "almalinux_mirror_network",
                "retryable_upstream_failure",
                None,
            ),
            (
                "mirror list answers oddly",
                {"answers": {network_url: _FakeResponse(status_code=418)}},
                "almalinux_mirror_network",
                "retryable_upstream_failure",
                "github_http_418",
            ),
            (
                "not a GitHub URL",
                {"pull_request": "https://gitlab.com/AlmaLinux/mirrors/pull/1"},
                "github",
                "invalid_malformed",
                "invalid_github_url",
            ),
            (
                "no reference in the path",
                {"pull_request": "https://github.com/AlmaLinux/mirrors"},
                "github",
                "invalid_malformed",
                "invalid_github_path",
            ),
            (
                "an issue",
                {"pull_request": "https://github.com/AlmaLinux/mirrors/issues/5"},
                "github",
                "invalid_malformed",
                "invalid_github_reference",
            ),
            (
                "another repository",
                {"pull_request": "https://github.com/someone/mirrors/pull/1"},
                "github",
                "invalid_wrong_repo",
                "wrong_github_repo",
            ),
        )
        for label, differs, check, status, detail in cases:
            with self.subTest(label):
                result = self._validate_over_the_network(**differs)  # type: ignore[arg-type]

                self.assertEqual((result[check]["status"], result[check].get("detail")), (status, detail))

    def test_a_commit_url_and_a_public_ipv6_mirror_are_accepted(self) -> None:
        commit_url = "https://github.com/AlmaLinux/mirrors/commit/abc123"
        result = self._validate_over_the_network(
            pull_request=commit_url,
            answers={
                commit_url: _FakeResponse(status_code=200),
                f"{commit_url}.diff": _FakeResponse(
                    status_code=200, body=b"+++ b/mirrors.d/mirror.example.org.yml\n"
                ),
            },
        )
        self.assertEqual((result["github"]["status"], result["github"]["expected_file_status"]), ("commit", "matched"))

        result = self._validate_over_the_network(
            domain="https://[2606:4700::6810:1]",
            answers={"https://[2606:4700::6810:1]/": _FakeResponse(status_code=200)},
            dns=["2606:4700::6810:1"] * 10,
        )
        self.assertEqual(
            (result["domain"]["status"], result["domain"]["url"]), ("reachable", "https://[2606:4700::6810:1]")
        )

    def test_checks_that_never_succeed_end_in_one_note_saying_what_failed(self) -> None:
        commit_url = "https://github.com/AlmaLinux/mirrors/commit/abc123"
        for label, domain, fetches, expected in (
            (
                "domain times out",
                "https://mirror.example.org",
                [requests.exceptions.ReadTimeout("slow")],
                "retryable failure (timeout)",
            ),
            (
                "TIME times out",
                "https://mirror.example.org",
                [_FakeResponse(status_code=200), requests.exceptions.ReadTimeout("slow")],
                "retryable failure (timeout)",
            ),
            # Without a usable domain there is no mirror file the commit could be checked for.
            ("unusable domain", "mailto:mirror@example.org", [], "commit URL is valid"),
        ):
            with self.subTest(label):
                membership_request = self._create_user_request(
                    responses=self._mirror_responses(domain=domain, pull_request=commit_url)
                )
                schedule_mirror_membership_validation(membership_request=membership_request)
                answers = iter(fetches * 3)

                def pinned(*_args: object, answers: Iterator[object] = answers, **_kwargs: object) -> _FakeResponse:
                    outcome = next(answers)
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

                with (
                    patch(
                        "core.public_address.socket.getaddrinfo",
                        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
                    ),
                    patch("core.mirror_membership_validation.pinned_request", side_effect=pinned),
                    patch(
                        "core.mirror_membership_validation.requests.get",
                        return_value=_FakeResponse(status_code=200),
                    ),
                ):
                    for _run in range(4):
                        call_command("membership_mirror_validation", "--force")

                [note] = Note.objects.filter(membership_request=membership_request, username=CUSTOS)
                self.assertIn(expected, note.content)
                membership_request.delete()

    def test_credentials_in_an_unusable_domain_answer_are_not_stored(self) -> None:
        for domain in (
            "https://bob:hunter2@mirror.example.org:99999/path",
            "https://bob:hunter2@[2606:4700::1]:8080",
            # No host left to keep, or not a web address at all.
            "https://bob:hunter2@",
            "ftp://bob:hunter2@mirror.example.org/x",
        ):
            with self.subTest(domain=domain):
                result = self._validate_over_the_network(domain=domain)

                self.assertEqual(result["domain"]["status"], "malformed")
                self.assertNotIn("hunter2", str(result))

    def test_a_queued_row_whose_request_is_no_longer_a_mirror_request_is_skipped(self) -> None:
        membership_request = self._create_user_request(membership_type_id="individual")
        MirrorMembershipValidation.objects.create(
            membership_request=membership_request,
            status=MirrorMembershipValidation.Status.pending,
            answer_fingerprint="stale",
            next_run_at=timezone.now(),
        )

        with patch("core.public_address.socket.getaddrinfo") as getaddrinfo:
            call_command("membership_mirror_validation")

        getaddrinfo.assert_not_called()
        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(
            (validation.status, validation.answer_fingerprint), (MirrorMembershipValidation.Status.skipped, "")
        )

    def test_the_answer_for_a_row_deleted_while_it_was_being_validated_is_dropped(self) -> None:
        membership_request = self._create_user_request()
        validation = MirrorMembershipValidation.objects.create(
            membership_request=membership_request,
            status=MirrorMembershipValidation.Status.running,
            answer_fingerprint="x",
            next_run_at=timezone.now(),
            claimed_at=timezone.now(),
        )
        MirrorMembershipValidation.objects.all().delete()

        note = finalize_validation(
            validation=validation,
            outcome=ValidationOutcome(
                overall_status=MirrorMembershipValidation.Status.completed, result={}, should_retry=False
            ),
            now=timezone.now(),
        )

        self.assertIsNone(note)
        self.assertFalse(MirrorMembershipValidation.objects.exists())
        self.assertFalse(Note.objects.filter(membership_request=membership_request).exists())

    def test_run_validation_prefers_retryable_over_soft_terminal_timestamp_failure(self) -> None:
        membership_request = self._create_user_request()

        with (
            patch(
                "core.mirror_membership_validation._validate_domain",
                return_value={"status": "reachable", "url": "https://mirror.example.org", "http_status": 200},
                autospec=True,
            ),
            patch(
                "core.mirror_membership_validation._validate_timestamp_files",
                return_value={"status": "not_found", "detail": "timestamp files not found", "checked_urls": []},
                autospec=True,
            ),
            patch(
                "core.mirror_membership_validation._validate_almalinux_mirror_network_registration",
                return_value={
                    "status": "registered",
                    "expected_file_path": "mirrors.d/mirror.example.org.yml",
                },
                autospec=True,
            ),
            patch(
                "core.mirror_membership_validation._validate_github_reference",
                return_value={"status": "retryable_upstream_failure", "http_status": 503},
                autospec=True,
            ),
        ):
            outcome = run_validation(membership_request=membership_request)

        self.assertEqual(outcome.overall_status, MirrorMembershipValidation.Status.failed_retryable)
        self.assertTrue(outcome.should_retry)

    def test_run_validation_keeps_unsafe_target_terminal_even_when_github_is_retryable(self) -> None:
        membership_request = self._create_user_request()

        with (
            patch(
                "core.mirror_membership_validation._validate_domain",
                return_value={"status": "unsafe_target", "detail": "unsafe_target", "url": "https://mirror.example.org"},
                autospec=True,
            ),
            patch(
                "core.mirror_membership_validation._validate_github_reference",
                return_value={"status": "retryable_upstream_failure", "http_status": 503},
                autospec=True,
            ),
        ):
            outcome = run_validation(membership_request=membership_request)

        self.assertEqual(outcome.overall_status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertFalse(outcome.should_retry)

    def _requests_get(self, url: str, **kwargs) -> _FakeResponse:
        _ = kwargs
        if url == "https://mirror.example.org":
            return _FakeResponse(status_code=200)
        if url == "https://mirror.example.org/almalinux/TIME":
            return _FakeResponse(status_code=200)
        if url == "https://mirror.example.org/almalinux-kitten/TIME":
            return _FakeResponse(status_code=404)
        if url == "https://github.com/AlmaLinux/mirrors/pull/123":
            return _FakeResponse(status_code=200)
        if url == "https://github.com/AlmaLinux/mirrors/pull/123.diff":
            return _FakeResponse(
                status_code=200,
                body=(
                    b"diff --git a/mirrors.d/mirror.example.org.yml b/mirrors.d/mirror.example.org.yml\n"
                    b"+++ b/mirrors.d/mirror.example.org.yml\n"
                ),
            )
        if url == self._mirror_network_lookup_url("mirror.example.org"):
            return _FakeResponse(status_code=200)
        if url.startswith("https://raw.githubusercontent.com/AlmaLinux/mirrors/refs/heads/master/mirrors.d/"):
            return _FakeResponse(status_code=404)
        raise AssertionError(f"unexpected URL: {url}")

    def _mirror_network_lookup_url(self, domain_or_hostname: str) -> str:
        hostname = urlsplit(domain_or_hostname).hostname or domain_or_hostname
        return f"https://raw.githubusercontent.com/AlmaLinux/mirrors/refs/heads/master/mirrors.d/{hostname}.yml"

    def _alma_timestamp_text(self, *, age: datetime.timedelta) -> bytes:
        timestamp = timezone.now().astimezone(datetime.UTC) - age
        return timestamp.strftime("%a %b %d %H:%M:%S UTC %Y\n").encode()

    def _call_membership_mirror_validation_command(self, *args: object, **options: object) -> str:
        with self.assertLogs("core.management.commands.membership_mirror_validation", level="INFO") as captured_logs:
            call_command("membership_mirror_validation", *args, **options)
        return "\n".join(captured_logs.output)

    def _bound_http_get(self, url: str) -> _FakeResponse:
        if url == "https://mirror.example.org":
            return _FakeResponse(status_code=200)
        if url == "https://mirror.example.org/TIME":
            return _FakeResponse(status_code=404)
        if url == "https://mirror.example.org/almalinux/TIME":
            return _FakeResponse(status_code=200, body=self._alma_timestamp_text(age=datetime.timedelta(hours=2)))
        if url == "https://mirror.example.org/almalinux-kitten/TIME":
            return _FakeResponse(status_code=404)
        raise AssertionError(f"unexpected bound URL: {url}")

    def test_user_submission_schedules_pending_validation_without_http(self) -> None:
        membership_request = self._create_user_request()

        with (
            patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.pending)
        self.assertEqual(validation.attempt_count, 0)
        self.assertEqual(validation.result, {})
        self.assertIsNotNone(validation.next_run_at)
        get_mock.assert_not_called()

    def test_org_submission_schedules_pending_validation_without_http(self) -> None:
        membership_request = self._create_org_request()

        with (
            patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        get_mock.assert_not_called()
        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.pending)

    def test_non_mirror_submission_does_not_schedule_validation(self) -> None:
        membership_request = self._create_user_request(membership_type_id="individual", responses=[{"Contributions": "Docs"}])

        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=membership_request).exists())

    def test_rfi_resubmission_requeues_when_mirror_answers_change(self) -> None:
        membership_request = self._create_user_request(status=MembershipRequest.Status.on_hold)
        validation = MirrorMembershipValidation.objects.create(
            membership_request=membership_request,
            status=MirrorMembershipValidation.Status.completed,
            answer_fingerprint="stale-fingerprint",
            attempt_count=3,
            next_run_at=timezone.now() + datetime.timedelta(days=1),
            result={"domain": {"status": "accessible"}},
            noted_result_fingerprint="stale-note",
        )

        with self.captureOnCommitCallbacks(execute=True):
            resubmit_membership_request(
                membership_request=membership_request,
                actor_username="alice",
                updated_responses=self._mirror_responses(
                    domain="https://mirror2.example.org",
                    pull_request="https://github.com/AlmaLinux/mirrors/pull/999",
                ),
            )

        validation.refresh_from_db()
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.pending)
        self.assertNotEqual(validation.answer_fingerprint, "stale-fingerprint")
        self.assertEqual(validation.attempt_count, 0)
        self.assertEqual(validation.result, {})
        self.assertEqual(validation.noted_result_fingerprint, "")

    def test_org_rfi_resubmission_requeues_when_mirror_answers_change(self) -> None:
        membership_request = self._create_org_request(status=MembershipRequest.Status.on_hold)
        validation = MirrorMembershipValidation.objects.create(
            membership_request=membership_request,
            status=MirrorMembershipValidation.Status.completed,
            answer_fingerprint="stale-fingerprint",
            attempt_count=2,
            next_run_at=timezone.now() + datetime.timedelta(days=1),
            result={"domain": {"status": "reachable"}},
            noted_result_fingerprint="stale-note",
        )

        with self.captureOnCommitCallbacks(execute=True):
            resubmit_membership_request(
                membership_request=membership_request,
                actor_username="alice",
                updated_responses=self._mirror_responses(
                    domain="https://mirror-org.example.org",
                    pull_request="https://github.com/AlmaLinux/mirrors/pull/456",
                    additional_info="Updated org mirror details",
                ),
            )

        validation.refresh_from_db()
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.pending)
        self.assertNotEqual(validation.answer_fingerprint, "stale-fingerprint")
        self.assertEqual(validation.attempt_count, 0)
        self.assertEqual(validation.result, {})
        self.assertEqual(validation.noted_result_fingerprint, "")

    def test_rfi_signal_noops_when_answers_are_unchanged(self) -> None:
        membership_request = self._create_user_request()
        fingerprint = mirror_answers_fingerprint(mirror_request_answers(membership_request))
        validation = MirrorMembershipValidation.objects.create(
            membership_request=membership_request,
            status=MirrorMembershipValidation.Status.completed,
            answer_fingerprint=fingerprint,
            attempt_count=2,
            next_run_at=timezone.now() + datetime.timedelta(days=1),
            result={"domain": {"status": "reachable"}},
            noted_result_fingerprint="kept-note",
        )

        astra_signals.membership_rfi_replied.send(
            sender=MembershipRequest,
            membership_request=membership_request,
            actor="alice",
        )

        validation.refresh_from_db()
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(validation.answer_fingerprint, fingerprint)
        self.assertEqual(validation.attempt_count, 2)
        self.assertEqual(validation.result, {"domain": {"status": "reachable"}})
        self.assertEqual(validation.noted_result_fingerprint, "kept-note")

    def test_resubmit_rejects_unchanged_normalized_answers(self) -> None:
        membership_request = self._create_user_request(status=MembershipRequest.Status.on_hold)

        with self.assertRaisesMessage(ValidationError, "Please update your request before resubmitting it"):
            resubmit_membership_request(
                membership_request=membership_request,
                actor_username="alice",
                updated_responses=[
                    {" Domain ": "mirror.example.org "},
                    {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
                    {" Additional info": "Primary EU mirror"},
                ],
            )

        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=membership_request).exists())

    def test_resubmit_persists_normalized_responses_from_direct_service_call(self) -> None:
        membership_request = self._create_user_request(status=MembershipRequest.Status.on_hold)

        with self.captureOnCommitCallbacks(execute=True):
            resubmit_membership_request(
                membership_request=membership_request,
                actor_username="alice",
                updated_responses=[
                    {" Domain ": " https://mirror2.example.org "},
                    {"Additional info": "Legacy clarification"},
                    {"Additional information": "Canonical clarification"},
                    {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/999"},
                    {"Empty value": "   "},
                ],
            )

        membership_request.refresh_from_db()
        self.assertEqual(
            membership_request.responses,
            [
                {"Domain": "https://mirror2.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/999"},
                {"Additional information": "Canonical clarification"},
            ],
        )

    def test_rfi_resubmission_requeues_when_only_alias_clarification_changes(self) -> None:
        membership_request = self._create_user_request(status=MembershipRequest.Status.on_hold)
        fingerprint = mirror_answers_fingerprint(mirror_request_answers(membership_request))
        validation = MirrorMembershipValidation.objects.create(
            membership_request=membership_request,
            status=MirrorMembershipValidation.Status.completed,
            answer_fingerprint=fingerprint,
            attempt_count=2,
            next_run_at=timezone.now() + datetime.timedelta(days=1),
            result={"domain": {"status": "reachable"}},
            noted_result_fingerprint="stale-note",
        )

        with self.captureOnCommitCallbacks(execute=True):
            resubmit_membership_request(
                membership_request=membership_request,
                actor_username="alice",
                updated_responses=[
                    {"Domain": "https://mirror.example.org"},
                    {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
                    {"Additional info": "Primary EU mirror"},
                    {"Additional information": "Updated clarification"},
                ],
            )

        membership_request.refresh_from_db()
        validation.refresh_from_db()
        self.assertEqual(membership_request.status, MembershipRequest.Status.pending)
        self.assertIsNone(membership_request.on_hold_at)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.pending)
        self.assertNotEqual(validation.answer_fingerprint, fingerprint)
        self.assertEqual(validation.result, {})

    def test_mirror_request_answers_fall_back_to_canonical_when_alias_blank(self) -> None:
        membership_type = MembershipType.objects.get(code="mirror")

        answers = mirror_request_answers_from_responses(
            membership_type=membership_type,
            responses=[
                {"Domain": "https://mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
                {"Additional info": "Primary EU mirror"},
                {"Additional information": "   "},
            ],
        )

        assert answers is not None
        self.assertEqual(answers.additional_info, "Primary EU mirror")

    def test_normalize_membership_request_responses_prefers_canonical_additional_information_for_non_mirror_rows(
        self,
    ) -> None:
        from core.membership_response_normalization import (
            ADDITIONAL_INFORMATION_QUESTION,
            normalize_membership_request_responses,
        )

        for responses in (
            [
                {"Additional info": "Legacy clarification"},
                {"Additional information": "Canonical clarification"},
            ],
            [
                {"Additional information": "Canonical clarification"},
                {"Additional info": "Legacy clarification"},
            ],
        ):
            with self.subTest(responses=responses):
                normalized = normalize_membership_request_responses(responses=responses)

                self.assertEqual(
                    normalized.as_responses(),
                    [{ADDITIONAL_INFORMATION_QUESTION: "Canonical clarification"}],
                )
                self.assertEqual(normalized.get(ADDITIONAL_INFORMATION_QUESTION), "Canonical clarification")

    def test_validate_github_reference_checks_pull_diff_for_expected_mirror_file(self) -> None:
        fetched_urls: list[tuple[str, bool]] = []

        def github_requests_get(url: str, **kwargs) -> _FakeResponse:
            fetched_urls.append((url, bool(kwargs.get("allow_redirects"))))
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=200)
            if url == "https://github.com/AlmaLinux/mirrors/pull/123.diff":
                return _FakeResponse(
                    status_code=200,
                    body=(
                        b"diff --git a/mirrors.d/linuxsoft.cern.ch.yml b/mirrors.d/linuxsoft.cern.ch.yml\n"
                        b"+++ b/mirrors.d/linuxsoft.cern.ch.yml\n"
                    ),
                )
            raise AssertionError(f"unexpected URL: {url}")

        with patch(
            "core.mirror_membership_validation.requests.get",
            side_effect=github_requests_get,
            autospec=True,
        ):
            result = _validate_github_reference(
                "https://github.com/AlmaLinux/mirrors/pull/123",
                expected_file_path="mirrors.d/linuxsoft.cern.ch.yml",
            )

        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["expected_file_status"], "matched")
        self.assertEqual(result["expected_file_path"], "mirrors.d/linuxsoft.cern.ch.yml")
        self.assertEqual(result["diff_url"], "https://github.com/AlmaLinux/mirrors/pull/123.diff")
        self.assertEqual(
            fetched_urls,
            [
                ("https://github.com/AlmaLinux/mirrors/pull/123", False),
                ("https://github.com/AlmaLinux/mirrors/pull/123.diff", True),
            ],
        )

    def test_validate_github_reference_marks_diff_fetch_timeout_retryable(self) -> None:
        def github_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=200)
            if url == "https://github.com/AlmaLinux/mirrors/pull/123.diff":
                raise requests.exceptions.Timeout("github diff timed out")
            raise AssertionError(f"unexpected URL: {url}")

        with patch(
            "core.mirror_membership_validation.requests.get",
            side_effect=github_requests_get,
            autospec=True,
        ):
            result = _validate_github_reference(
                "https://github.com/AlmaLinux/mirrors/pull/123",
                expected_file_path="mirrors.d/mirror.example.org.yml",
            )

        self.assertEqual(result["status"], "retryable_upstream_failure")
        self.assertEqual(result["detail"], "timeout")
        self.assertEqual(result["diff_url"], "https://github.com/AlmaLinux/mirrors/pull/123.diff")
        self.assertEqual(result["expected_file_path"], "mirrors.d/mirror.example.org.yml")

    def test_command_writes_terminal_summary_note_once(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(validation.result["almalinux_mirror_network"]["status"], "registered")
        self.assertEqual(validation.result["github"]["expected_file_status"], "matched")
        notes = list(Note.objects.filter(membership_request=membership_request, username=CUSTOS).order_by("pk"))
        self.assertEqual(len(notes), 1)
        self.assertIn("Mirror validation summary", notes[0].content)
        self.assertIn("Domain responds: ✓ reachable", notes[0].content)
        self.assertIn("Mirror timestamp is current: ✓ up-to-date", notes[0].content)
        self.assertIn("AlmaLinux mirror network registration: ✓ registered", notes[0].content)
        self.assertIn(
            "GitHub pull request is valid: ✓ valid; touches mirrors.d/mirror.example.org.yml",
            notes[0].content,
        )

    def test_command_marks_not_registered_mirror_network_as_terminal_failure(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(domain="https://not-registered.example.org"),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        def bound_http_get(url: str) -> _FakeResponse:
            if url == "https://not-registered.example.org":
                return _FakeResponse(status_code=200)
            if url == "https://not-registered.example.org/TIME":
                return _FakeResponse(status_code=404)
            if url == "https://not-registered.example.org/almalinux/TIME":
                return _FakeResponse(status_code=200, body=self._alma_timestamp_text(age=datetime.timedelta(hours=2)))
            if url == "https://not-registered.example.org/almalinux-kitten/TIME":
                return _FakeResponse(status_code=404)
            raise AssertionError(f"unexpected bound URL: {url}")

        def github_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=200)
            if url == "https://github.com/AlmaLinux/mirrors/pull/123.diff":
                return _FakeResponse(
                    status_code=200,
                    body=(
                        b"diff --git a/mirrors.d/not-registered.example.org.yml b/mirrors.d/not-registered.example.org.yml\n"
                        b"+++ b/mirrors.d/not-registered.example.org.yml\n"
                    ),
                )
            if url == self._mirror_network_lookup_url("not-registered.example.org"):
                return _FakeResponse(status_code=404)
            raise AssertionError(f"unexpected URL: {url}")

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=github_requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(validation.result["almalinux_mirror_network"]["status"], "not_registered")
        self.assertIn("AlmaLinux mirror network registration: ✗ not registered", note.content)

    def test_command_rejects_github_reference_that_does_not_touch_expected_mirror_file(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        def github_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=200)
            if url == "https://github.com/AlmaLinux/mirrors/pull/123.diff":
                return _FakeResponse(
                    status_code=200,
                    body=(
                        b"diff --git a/mirrors.d/other.example.org.yml b/mirrors.d/other.example.org.yml\n"
                        b"+++ b/mirrors.d/other.example.org.yml\n"
                    ),
                )
            if url == self._mirror_network_lookup_url("mirror.example.org"):
                return _FakeResponse(status_code=200)
            raise AssertionError(f"unexpected URL: {url}")

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=github_requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(validation.result["github"]["status"], "invalid_missing_expected_file")
        self.assertEqual(validation.result["github"]["expected_file_status"], "missing")
        self.assertIn(
            "GitHub pull request is valid: ✗ does not touch mirrors.d/mirror.example.org.yml",
            note.content,
        )

    def test_command_marks_stale_mirror_status_in_summary_note(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        def bound_http_get(url: str) -> _FakeResponse:
            if url == "https://mirror.example.org":
                return _FakeResponse(status_code=200)
            if url == "https://mirror.example.org/TIME":
                return _FakeResponse(status_code=404)
            if url == "https://mirror.example.org/almalinux/TIME":
                return _FakeResponse(status_code=200, body=self._alma_timestamp_text(age=datetime.timedelta(days=2)))
            if url == "https://mirror.example.org/almalinux-kitten/TIME":
                return _FakeResponse(status_code=404)
            raise AssertionError(f"unexpected bound URL: {url}")

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(validation.result["timestamp"]["status"], "stale")
        self.assertIn("Mirror timestamp is current: ✗ stale", note.content)

    def test_command_treats_invalid_time_content_as_not_found(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        def bound_http_get(url: str) -> _FakeResponse:
            if url == "https://mirror.example.org":
                return _FakeResponse(status_code=200)
            if url == "https://mirror.example.org/TIME":
                return _FakeResponse(status_code=404)
            if url == "https://mirror.example.org/almalinux/TIME":
                return _FakeResponse(status_code=200, body=b"not-a-real-timestamp\n")
            if url == "https://mirror.example.org/almalinux-kitten/TIME":
                return _FakeResponse(status_code=404)
            if url == "https://mirror.example.org/alma/TIME":
                return _FakeResponse(status_code=404)
            raise AssertionError(f"unexpected bound URL: {url}")

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(validation.result["timestamp"]["status"], "not_found")
        self.assertIn("Mirror timestamp is current: ✗ not found", note.content)

    def test_command_accepts_alma_prefix_time_file_when_standard_paths_missing(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(domain="https://almalinux.mirrors.itworxx.de/"),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        def bound_http_get(url: str) -> _FakeResponse:
            if url == "https://almalinux.mirrors.itworxx.de":
                return _FakeResponse(status_code=200)
            if url == "https://almalinux.mirrors.itworxx.de/TIME":
                return _FakeResponse(status_code=404)
            if url == "https://almalinux.mirrors.itworxx.de/almalinux/TIME":
                return _FakeResponse(status_code=404)
            if url == "https://almalinux.mirrors.itworxx.de/almalinux-kitten/TIME":
                return _FakeResponse(status_code=404)
            if url == "https://almalinux.mirrors.itworxx.de/alma/TIME":
                return _FakeResponse(status_code=200, body=self._alma_timestamp_text(age=datetime.timedelta(hours=2)))
            raise AssertionError(f"unexpected bound URL: {url}")

        def github_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=200)
            if url == "https://github.com/AlmaLinux/mirrors/pull/123.diff":
                return _FakeResponse(
                    status_code=200,
                    body=(
                        b"diff --git a/mirrors.d/almalinux.mirrors.itworxx.de.yml b/mirrors.d/almalinux.mirrors.itworxx.de.yml\n"
                        b"+++ b/mirrors.d/almalinux.mirrors.itworxx.de.yml\n"
                    ),
                )
            if url == self._mirror_network_lookup_url("almalinux.mirrors.itworxx.de"):
                return _FakeResponse(status_code=200)
            raise AssertionError(f"unexpected URL: {url}")

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=github_requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(validation.result["timestamp"]["status"], "up_to_date")
        self.assertEqual(
            validation.result["timestamp"]["url"],
            "https://almalinux.mirrors.itworxx.de/alma/TIME",
        )
        self.assertEqual(
            validation.result["timestamp"]["checked_urls"],
            [
                "https://almalinux.mirrors.itworxx.de/TIME",
                "https://almalinux.mirrors.itworxx.de/almalinux/TIME",
                "https://almalinux.mirrors.itworxx.de/almalinux-kitten/TIME",
                "https://almalinux.mirrors.itworxx.de/alma/TIME",
            ],
        )
        self.assertIn("Mirror timestamp is current: ✓ up-to-date", note.content)

    def test_command_redacts_userinfo_from_stored_mirror_urls_and_notes(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="https://user:secret@mirror.example.org:443/private/token123/?token=secret",
            ),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        sanitized_domain_url = "https://mirror.example.org:443"
        sanitized_timestamp_url = "https://mirror.example.org:443/almalinux/TIME"
        checked_domain_url = "https://mirror.example.org:443/private/token123"
        checked_root_timestamp_url = "https://mirror.example.org:443/TIME"
        checked_timestamp_url = "https://mirror.example.org:443/almalinux/TIME"

        def bound_http_get(url: str) -> _FakeResponse:
            if url == checked_domain_url:
                return _FakeResponse(status_code=200)
            if url == checked_root_timestamp_url:
                return _FakeResponse(status_code=404)
            if url == checked_timestamp_url:
                return _FakeResponse(status_code=200, body=self._alma_timestamp_text(age=datetime.timedelta(hours=2)))
            if url == "https://mirror.example.org:443/almalinux-kitten/TIME":
                return _FakeResponse(status_code=404)
            return _FakeResponse(status_code=404)

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)

        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(validation.result["domain"]["url"], sanitized_domain_url)
        self.assertEqual(validation.result["timestamp"]["url"], sanitized_timestamp_url)
        self.assertEqual(
            validation.result["timestamp"]["checked_urls"],
            [
                f"{sanitized_domain_url}/TIME",
                sanitized_timestamp_url,
            ],
        )
        self.assertEqual(validation.result["answers"]["domain_url"], sanitized_domain_url)
        self.assertNotIn("user:secret@", str(validation.result))
        self.assertNotIn("token=secret", str(validation.result))
        self.assertNotIn("private/token123", str(validation.result))
        self.assertNotIn("user:secret@", note.content)
        self.assertNotIn("token=secret", note.content)
        self.assertNotIn("private/token123", note.content)
        self.assertIn("Mirror timestamp is current: ✓ up-to-date", note.content)
        self.assertNotIn(sanitized_timestamp_url, note.content)

    def test_command_rejects_private_target_without_outbound_http(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(domain="https://127.0.0.1", pull_request="https://github.com/AlmaLinux/mirrors/pull/123"),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        with patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock:
            get_mock.return_value = _FakeResponse(status_code=200)
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertIn("unsafe target", note.content)
        self.assertNotIn("127.0.0.1", note.content)
        get_mock.assert_called_once_with(
            "https://github.com/AlmaLinux/mirrors/pull/123",
            allow_redirects=False,
            stream=True,
            timeout=5,
        )

    def test_command_rejects_rebinding_target_before_timestamp_fetch(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="https://rebind.example.org",
                pull_request="https://github.com/AlmaLinux/mirrors/pull/123",
            ),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        resolution_count = 0
        bound_hosts: list[tuple[str, str | None, str | None, str]] = []

        def rebinding_getaddrinfo(
            host: str,
            port: int,
            **kwargs,
        ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
            _ = kwargs
            nonlocal resolution_count
            if host != "rebind.example.org":
                raise AssertionError(f"unexpected hostname lookup: {host}")
            resolution_count += 1
            if resolution_count == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.10.50", port))]

        def bound_urlopen(
            pool_self,
            method: str,
            url: str,
            *,
            headers: dict[str, str] | None = None,
            **kwargs,
        ) -> _FakeUrllib3Response:
            _ = kwargs
            bound_hosts.append((pool_self.host, getattr(pool_self, "assert_hostname", None), headers.get("Host") if headers else None, url))
            self.assertEqual(pool_self.host, "93.184.216.34")
            self.assertEqual(getattr(pool_self, "assert_hostname", None), "rebind.example.org")
            self.assertEqual(headers, {"Host": "rebind.example.org"})
            self.assertEqual(method, "GET")
            self.assertEqual(url, "/")
            return _FakeUrllib3Response(status=200)

        def github_only_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=200)
            if url == "https://github.com/AlmaLinux/mirrors/pull/123.diff":
                return _FakeResponse(
                    status_code=200,
                    body=(
                        b"diff --git a/mirrors.d/rebind.example.org.yml b/mirrors.d/rebind.example.org.yml\n"
                        b"+++ b/mirrors.d/rebind.example.org.yml\n"
                    ),
                )
            if url == self._mirror_network_lookup_url("rebind.example.org"):
                return _FakeResponse(status_code=404)
            raise AssertionError(f"mirror-domain fetch bypassed bound transport: {url}")

        with (
            patch(
                "core.public_address.socket.getaddrinfo",
                side_effect=rebinding_getaddrinfo,
                autospec=True,
            ),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=github_only_requests_get,
                autospec=True,
            ),
            patch(
                "urllib3.connectionpool.HTTPSConnectionPool.urlopen",
                side_effect=bound_urlopen,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(validation.result["domain"]["status"], "reachable")
        self.assertEqual(validation.result["timestamp"]["status"], "unsafe_target")
        self.assertEqual(bound_hosts, [("93.184.216.34", "rebind.example.org", "rebind.example.org", "/")])
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertIn("unsafe target", note.content)
        self.assertNotIn("192.168.10.50", note.content)

    def test_undecodable_idna_domain_is_malformed_and_never_reaches_the_network(self) -> None:
        # 58 CJK characters pass URLValidator but exceed the 63-byte IDNA label limit.
        domain = f"https://{'\u4e2d' * 58}.com"

        with patch("core.public_address.socket.getaddrinfo", autospec=True) as getaddrinfo:
            result = _validate_domain(domain)

        self.assertEqual(result["status"], "malformed")
        getaddrinfo.assert_not_called()

    def test_domain_with_non_web_port_is_malformed(self) -> None:
        with patch("core.mirror_membership_validation._bound_http_get", autospec=True) as bound_get:
            result = _validate_domain("https://mirror.example.org:8080")

        self.assertEqual(result["status"], "malformed")
        bound_get.assert_not_called()

    def test_domain_with_standard_ports_is_accepted(self) -> None:
        for url in ("https://mirror.example.org:443", "http://mirror.example.org:80", "https://mirror.example.org"):
            with (
                self.subTest(url=url),
                patch(
                    "core.mirror_membership_validation._bound_http_get",
                    return_value=_FakeResponse(status_code=200),
                    autospec=True,
                ),
            ):
                self.assertEqual(_validate_domain(url)["status"], "reachable")

    def test_form_field_rejects_undecodable_hostname_and_non_web_port(self) -> None:
        field = _AssumedSchemeURLField(assume_scheme="https", required=False)
        for value in (f"{'\u4e2d' * 58}.com", "mirror.example.org:8080"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                field.clean(value)
        self.assertEqual(field.clean("mirror.example.org"), "https://mirror.example.org")

    def test_timestamp_body_decode_error_is_retryable_instead_of_raising(self) -> None:
        class _BrokenBody(_FakeUrllib3Response):
            def read(self, amt: int | None = None, decode_content: bool = False) -> bytes:
                raise urllib3.exceptions.DecodeError("bad gzip")

        class _Pool:
            def close(self) -> None:
                return None

        response = BoundHTTPResponse(response=_BrokenBody(status=200), pool=_Pool())  # type: ignore[arg-type]
        with patch("core.mirror_membership_validation._bound_http_get", return_value=response, autospec=True):
            result = _validate_timestamp_files("https://mirror.example.org")

        self.assertEqual(result["status"], "retryable_failure")

    def test_github_diff_body_read_error_is_retryable_instead_of_raising(self) -> None:
        class _BrokenDiff(_FakeResponse):
            @override
            def iter_content(self, chunk_size: int = 1):
                raise requests.exceptions.ChunkedEncodingError("truncated")

        def fake_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url.endswith(".diff"):
                return _BrokenDiff(status_code=200)
            return _FakeResponse(status_code=200)

        with patch("core.mirror_membership_validation.requests.get", side_effect=fake_get, autospec=True):
            result = _validate_github_reference(
                "https://github.com/AlmaLinux/mirrors/pull/123",
                expected_file_path="mirrors.d/mirror.example.org.yml",
            )

        self.assertEqual(result["status"], "retryable_upstream_failure")

    def test_command_marks_malformed_domain_terminally(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="mailto:mirror@example.org",
                pull_request="https://github.com/AlmaLinux/mirrors/pull/123",
            ),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        with patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock:
            get_mock.return_value = _FakeResponse(status_code=200)
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertIn("invalid_http_url", note.content)
        get_mock.assert_called_once_with(
            "https://github.com/AlmaLinux/mirrors/pull/123",
            allow_redirects=False,
            stream=True,
            timeout=5,
        )

    def test_malformed_credential_bearing_domain_does_not_leak_userinfo(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="https://user:secret@mirror.example.org:badport",
                pull_request="https://github.com/AlmaLinux/mirrors/pull/123",
            ),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        with patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock:
            get_mock.return_value = _FakeResponse(status_code=200)
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)

        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(validation.result["domain"]["status"], "malformed")
        self.assertEqual(validation.result["domain"]["url"], "https://mirror.example.org")
        self.assertEqual(validation.result["answers"]["domain_url"], "https://mirror.example.org")
        self.assertEqual(validation.result["timestamp"]["checked_urls"], [])
        self.assertNotIn("user:secret@", str(validation.result))
        self.assertNotIn("user:secret@", note.content)
        self.assertIn("invalid_http_url", note.content)
        get_mock.assert_called_once_with(
            "https://github.com/AlmaLinux/mirrors/pull/123",
            allow_redirects=False,
            stream=True,
            timeout=5,
        )

    def test_command_redacts_userinfo_from_github_urls_in_results_and_notes(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                pull_request="https://user:token@github.com/AlmaLinux/infra/pull/123?token=secret",
            ),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch("core.mirror_membership_validation.requests.get", side_effect=self._requests_get, autospec=True),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)

        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(
            validation.result["answers"]["pull_request_url"],
            "https://github.com",
        )
        self.assertEqual(validation.result["github"]["status"], "invalid_wrong_repo")
        self.assertEqual(
            validation.result["github"]["url"],
            "https://github.com",
        )
        self.assertNotIn("user:token@", str(validation.result))
        self.assertNotIn("token=secret", str(validation.result))
        self.assertNotIn("/AlmaLinux/infra/pull/123", str(validation.result))
        self.assertNotIn("user:token@", note.content)
        self.assertNotIn("token=secret", note.content)
        self.assertIn("invalid wrong repo", note.content)

    def test_validate_github_reference_redacts_userinfo_on_error_paths(self) -> None:
        malformed_result = _validate_github_reference("https://user:token@github.com/AlmaLinux?token=secret")
        self.assertEqual(malformed_result["status"], "invalid_malformed")
        self.assertEqual(malformed_result["url"], "https://github.com")

        wrong_repo_result = _validate_github_reference(
            "https://user:token@github.com/AlmaLinux/infra/pull/123?token=secret",
        )
        self.assertEqual(wrong_repo_result["status"], "invalid_wrong_repo")
        self.assertEqual(
            wrong_repo_result["url"],
            "https://github.com",
        )

        with patch(
            "core.mirror_membership_validation.requests.get",
            side_effect=requests.exceptions.Timeout("github timed out"),
            autospec=True,
        ):
            retryable_result = _validate_github_reference(
                "https://user:token@github.com/AlmaLinux/mirrors/pull/123?token=secret",
            )

        self.assertEqual(retryable_result["status"], "retryable_upstream_failure")
        self.assertEqual(
            retryable_result["url"],
            "https://github.com/AlmaLinux/mirrors/pull/123",
        )
        self.assertNotIn("user:token@", str(malformed_result))
        self.assertNotIn("user:token@", str(wrong_repo_result))
        self.assertNotIn("user:token@", str(retryable_result))
        self.assertNotIn("token=secret", str(malformed_result))
        self.assertNotIn("token=secret", str(wrong_repo_result))
        self.assertNotIn("token=secret", str(retryable_result))
        self.assertNotIn("/AlmaLinux", str(malformed_result))
        self.assertNotIn("/AlmaLinux/infra/pull/123", str(wrong_repo_result))

    def test_command_classifies_github_not_found(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        def not_found_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=404)
            return self._requests_get(url, **kwargs)

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=not_found_requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertEqual(validation.result["github"]["status"], "invalid_not_found")
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertIn("not found", note.content)

    def test_command_accepts_github_commit_reference_variants(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                pull_request="http://www.github.com/AlmaLinux/mirrors/commit/abc123/?diff=split#top",
            ),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        def commit_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/commit/abc123":
                return _FakeResponse(status_code=200)
            if url == "https://github.com/AlmaLinux/mirrors/commit/abc123.diff":
                return _FakeResponse(
                    status_code=200,
                    body=(
                        b"diff --git a/mirrors.d/mirror.example.org.yml b/mirrors.d/mirror.example.org.yml\n"
                        b"+++ b/mirrors.d/mirror.example.org.yml\n"
                    ),
                )
            return self._requests_get(url, **kwargs)

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=commit_requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(validation.result["github"]["status"], "commit")
        self.assertEqual(
            validation.result["github"]["url"],
            "https://github.com/AlmaLinux/mirrors/commit/abc123",
        )

    def test_closed_requests_are_deleted_regardless_of_validation_status(self) -> None:
        scenario_rows = [
            (MembershipRequest.Status.approved, MirrorMembershipValidation.Status.pending, timezone.now()),
            (
                MembershipRequest.Status.rejected,
                MirrorMembershipValidation.Status.completed,
                timezone.now() + datetime.timedelta(days=1),
            ),
            (
                MembershipRequest.Status.ignored,
                MirrorMembershipValidation.Status.failed_retryable,
                timezone.now() + datetime.timedelta(days=1),
            ),
            (
                MembershipRequest.Status.rescinded,
                MirrorMembershipValidation.Status.failed_terminal,
                timezone.now() + datetime.timedelta(days=1),
            ),
            (
                MembershipRequest.Status.approved,
                MirrorMembershipValidation.Status.skipped,
                timezone.now() + datetime.timedelta(days=1),
            ),
            (
                MembershipRequest.Status.rejected,
                MirrorMembershipValidation.Status.running,
                timezone.now() + datetime.timedelta(days=1),
            ),
        ]

        request_ids: list[int] = []
        validation_ids: list[int] = []
        for request_status, validation_status, next_run_at in scenario_rows:
            membership_request = self._create_user_request()
            with self.captureOnCommitCallbacks(execute=True):
                record_membership_request_created(
                    membership_request=membership_request,
                    actor_username="alice",
                    send_submitted_email=False,
                )

            membership_request.status = request_status
            membership_request.save(update_fields=["status"])

            validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
            validation.status = validation_status
            validation.next_run_at = next_run_at
            validation.attempt_count = 1 if validation_status != MirrorMembershipValidation.Status.pending else 0
            validation.result = {"domain": {"status": "reachable"}} if validation_status != MirrorMembershipValidation.Status.pending else {}
            if validation_status == MirrorMembershipValidation.Status.running:
                validation.claimed_at = timezone.now()
                validation.claim_expires_at = timezone.now() + datetime.timedelta(minutes=5)
                validation.save(
                    update_fields=[
                        "status",
                        "next_run_at",
                        "attempt_count",
                        "result",
                        "claimed_at",
                        "claim_expires_at",
                    ]
                )
            else:
                validation.save(update_fields=["status", "next_run_at", "attempt_count", "result"])

            request_ids.append(membership_request.pk)
            validation_ids.append(validation.pk)

        with patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock:
            call_command("membership_mirror_validation")

        for request_id, validation_id in zip(request_ids, validation_ids, strict=True):
            self.assertFalse(MirrorMembershipValidation.objects.filter(pk=validation_id).exists())
            self.assertFalse(Note.objects.filter(membership_request_id=request_id, username=CUSTOS).exists())
        get_mock.assert_not_called()

    def test_stale_running_result_does_not_overwrite_resubmitted_answers(self) -> None:
        membership_request = self._create_user_request()
        initial_answers = mirror_request_answers(membership_request)
        validation = MirrorMembershipValidation.objects.create(
            membership_request=membership_request,
            status=MirrorMembershipValidation.Status.running,
            answer_fingerprint=mirror_answers_fingerprint(initial_answers),
            next_run_at=timezone.now(),
            claimed_at=timezone.now(),
            claim_expires_at=timezone.now() + datetime.timedelta(minutes=5),
        )
        stale_validation = MirrorMembershipValidation.objects.get(pk=validation.pk)

        membership_request.responses = self._mirror_responses(
            domain="https://mirror2.example.org",
            pull_request="https://github.com/AlmaLinux/mirrors/pull/999",
        )
        membership_request.save(update_fields=["responses"])
        schedule_mirror_membership_validation(membership_request=membership_request)

        note_content = finalize_validation(
            validation=stale_validation,
            outcome=ValidationOutcome(
                overall_status=MirrorMembershipValidation.Status.completed,
                result={
                    "domain": {"status": "reachable", "url": "https://mirror.example.org"},
                    "timestamp": {"status": "up_to_date", "url": "https://mirror.example.org/almalinux/TIME"},
                    "github": {"status": "valid", "url": "https://github.com/AlmaLinux/mirrors/pull/123"},
                },
                should_retry=False,
            ),
            now=timezone.now(),
        )

        validation.refresh_from_db()
        self.assertIsNone(note_content)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.pending)
        self.assertEqual(
            validation.answer_fingerprint,
            mirror_answers_fingerprint(mirror_request_answers(membership_request)),
        )
        self.assertEqual(validation.result, {})
        self.assertFalse(Note.objects.filter(membership_request=membership_request, username=CUSTOS).exists())

    def test_command_dry_run_does_not_mutate_state(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        validation.status = MirrorMembershipValidation.Status.failed_retryable
        validation.result = {"domain": {"status": "failed", "detail": "stale result"}}
        validation.attempt_count = 2
        validation.last_attempt_at = timezone.now() - datetime.timedelta(hours=2)
        validation.next_run_at = timezone.now() - datetime.timedelta(minutes=5)
        validation.claimed_at = timezone.now() - datetime.timedelta(hours=1)
        validation.claim_expires_at = timezone.now() - datetime.timedelta(minutes=55)
        validation.noted_result_fingerprint = "prior-note-fingerprint"
        validation.noted_at = timezone.now() - datetime.timedelta(hours=3)
        validation.save(
            update_fields=[
                "status",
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
        expected_persisted_state = {
            "status": validation.status,
            "answer_fingerprint": validation.answer_fingerprint,
            "result": validation.result,
            "attempt_count": validation.attempt_count,
            "last_attempt_at": validation.last_attempt_at,
            "next_run_at": validation.next_run_at,
            "claimed_at": validation.claimed_at,
            "claim_expires_at": validation.claim_expires_at,
            "noted_result_fingerprint": validation.noted_result_fingerprint,
            "noted_at": validation.noted_at,
            "updated_at": validation.updated_at,
        }

        with (
            patch(
                "core.mirror_membership_validation._bound_http_get",
                side_effect=self._bound_http_get,
                autospec=True,
            ) as bound_get_mock,
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ) as get_mock,
        ):
            command_output = self._call_membership_mirror_validation_command("--dry-run")

        validation.refresh_from_db()
        self.assertEqual(
            {
                "status": validation.status,
                "answer_fingerprint": validation.answer_fingerprint,
                "result": validation.result,
                "attempt_count": validation.attempt_count,
                "last_attempt_at": validation.last_attempt_at,
                "next_run_at": validation.next_run_at,
                "claimed_at": validation.claimed_at,
                "claim_expires_at": validation.claim_expires_at,
                "noted_result_fingerprint": validation.noted_result_fingerprint,
                "noted_at": validation.noted_at,
                "updated_at": validation.updated_at,
            },
            expected_persisted_state,
        )
        self.assertFalse(Note.objects.filter(membership_request=membership_request, username=CUSTOS).exists())
        self.assertIn("dry-run", command_output.lower())
        self.assertIn(str(membership_request.pk), command_output)
        # The mirror URL is user-supplied, so a dry run never makes an outbound request.
        bound_get_mock.assert_not_called()
        get_mock.assert_not_called()

    def test_command_force_processes_retryable_row_before_next_run(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        def retryable_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=503)
            return self._requests_get(url, **kwargs)

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=retryable_requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_retryable)
        self.assertGreater(validation.next_run_at, timezone.now())
        self.assertEqual(Note.objects.filter(membership_request=membership_request, username=CUSTOS).count(), 0)

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation", "--force")

        validation.refresh_from_db()
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(Note.objects.filter(membership_request=membership_request, username=CUSTOS).count(), 1)

    def test_command_reclaims_expired_claims(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        validation.status = MirrorMembershipValidation.Status.running
        validation.claimed_at = timezone.now() - datetime.timedelta(minutes=10)
        validation.claim_expires_at = timezone.now() - datetime.timedelta(minutes=5)
        validation.save(update_fields=["status", "claimed_at", "claim_expires_at"])

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            command_output = self._call_membership_mirror_validation_command()

        validation.refresh_from_db()
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertIn("reclaimed", command_output.lower())

    def test_command_retries_then_terminally_notes_after_retry_exhaustion(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=requests.exceptions.Timeout("github timed out"),
                autospec=True,
            ),
        ):
            call_command("membership_mirror_validation", "--force")
            call_command("membership_mirror_validation", "--force")
            call_command("membership_mirror_validation", "--force")

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        note = Note.objects.get(membership_request=membership_request, username=CUSTOS)
        self.assertIn("retry exhausted", note.content)

    def test_command_request_id_processes_request_without_existing_validation_row(self) -> None:
        membership_request = self._create_user_request()

        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=membership_request).exists())

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            command_output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(validation.attempt_count, 1)
        self.assertIn(f"mirror_validation.processing_direct: {membership_request.pk}", command_output)
        self.assertIn(
            "debug: domain target=https://mirror.example.org result=reachable",
            command_output,
        )
        self.assertIn(
            "debug: GitHub target=https://github.com/AlmaLinux/mirrors/pull/123 diff=https://github.com/AlmaLinux/mirrors/pull/123.diff result=valid",
            command_output,
        )

    def test_command_request_id_reruns_completed_validation_with_sanitized_debug_output(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="https://user:secret@mirror.example.org:443/private/token123/?token=secret",
                pull_request="https://user:secret@github.com/AlmaLinux/mirrors/pull/123?token=secret",
            ),
        )
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        validation.status = MirrorMembershipValidation.Status.completed
        validation.attempt_count = 2
        validation.next_run_at = timezone.now() + datetime.timedelta(days=1)
        validation.result = {"domain": {"status": "reachable", "url": "https://mirror.example.org:443"}}
        validation.save(update_fields=["status", "attempt_count", "next_run_at", "result"])

        checked_domain_url = "https://mirror.example.org:443/private/token123"
        checked_root_timestamp_url = "https://mirror.example.org:443/TIME"
        checked_timestamp_url = "https://mirror.example.org:443/almalinux/TIME"

        def bound_http_get(url: str) -> _FakeResponse:
            if url == checked_domain_url:
                return _FakeResponse(status_code=200)
            if url == checked_root_timestamp_url:
                return _FakeResponse(status_code=404)
            if url == checked_timestamp_url:
                return _FakeResponse(status_code=200, body=self._alma_timestamp_text(age=datetime.timedelta(hours=2)))
            if url == "https://mirror.example.org:443/almalinux-kitten/TIME":
                return _FakeResponse(status_code=404)
            raise AssertionError(f"unexpected bound URL: {url}")

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            command_output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )

        validation.refresh_from_db()
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.completed)
        self.assertEqual(validation.attempt_count, 3)
        self.assertIn(
            "debug: domain target=https://mirror.example.org:443 result=reachable",
            command_output,
        )
        self.assertIn(
            "debug: mirror targets=https://mirror.example.org:443/TIME, https://mirror.example.org:443/almalinux/TIME result=up_to_date",
            command_output,
        )
        self.assertIn(
            "debug: AlmaLinux mirror network target=https://raw.githubusercontent.com/AlmaLinux/mirrors/refs/heads/master/mirrors.d/mirror.example.org.yml result=registered",
            command_output,
        )
        self.assertIn(
            "debug: GitHub target=https://github.com/AlmaLinux/mirrors/pull/123 diff=https://github.com/AlmaLinux/mirrors/pull/123.diff result=valid",
            command_output,
        )
        self.assertNotIn("user:secret@", command_output)
        self.assertNotIn("token=secret", command_output)
        self.assertNotIn("/private/token123", command_output)

    def test_command_request_id_deletes_closed_request_validation_without_note_or_debug_output(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        membership_request.status = MembershipRequest.Status.approved
        membership_request.save(update_fields=["status"])

        with (
            patch("core.mirror_membership_validation._bound_http_get", autospec=True) as bound_get_mock,
            patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock,
        ):
            output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )

        self.assertFalse(MirrorMembershipValidation.objects.filter(pk=validation.pk).exists())
        self.assertFalse(Note.objects.filter(membership_request=membership_request, username=CUSTOS).exists())
        self.assertIn(
            f"mirror_validation.deleted_closed_request_direct_stdout: {membership_request.pk}",
            output,
        )
        self.assertNotIn("debug:", output)
        bound_get_mock.assert_not_called()
        get_mock.assert_not_called()

    def test_command_request_id_closed_request_without_row_does_not_recreate_validation(self) -> None:
        membership_request = self._create_user_request(status=MembershipRequest.Status.approved)

        with (
            patch("core.mirror_membership_validation._bound_http_get", autospec=True) as bound_get_mock,
            patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock,
        ):
            output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )

        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=membership_request).exists())
        self.assertFalse(Note.objects.filter(membership_request=membership_request, username=CUSTOS).exists())
        self.assertIn(
                f"mirror_validation.no_closed_request_row_direct: {membership_request.pk}",
            output,
        )
        self.assertNotIn("debug:", output)
        bound_get_mock.assert_not_called()
        get_mock.assert_not_called()

    def test_command_request_id_dry_run_does_not_mutate_state_and_emits_debug_output_and_preview(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        validation.status = MirrorMembershipValidation.Status.completed
        validation.attempt_count = 2
        validation.last_attempt_at = timezone.now() - datetime.timedelta(hours=4)
        validation.next_run_at = timezone.now() + datetime.timedelta(days=1)
        validation.claimed_at = timezone.now() - datetime.timedelta(hours=1)
        validation.claim_expires_at = timezone.now() - datetime.timedelta(minutes=30)
        validation.result = {"domain": {"status": "reachable", "url": "https://mirror.example.org"}}
        validation.noted_result_fingerprint = "persisted-fingerprint"
        validation.noted_at = timezone.now() - datetime.timedelta(hours=6)
        validation.save(
            update_fields=[
                "status",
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
        expected_persisted_state = {
            "status": validation.status,
            "answer_fingerprint": validation.answer_fingerprint,
            "result": validation.result,
            "attempt_count": validation.attempt_count,
            "last_attempt_at": validation.last_attempt_at,
            "next_run_at": validation.next_run_at,
            "claimed_at": validation.claimed_at,
            "claim_expires_at": validation.claim_expires_at,
            "noted_result_fingerprint": validation.noted_result_fingerprint,
            "noted_at": validation.noted_at,
            "updated_at": validation.updated_at,
        }

        with (
            patch(
                "core.mirror_membership_validation._bound_http_get",
                side_effect=self._bound_http_get,
                autospec=True,
            ) as bound_get_mock,
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ) as get_mock,
        ):
            output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
                "--dry-run",
            )

        validation.refresh_from_db()
        self.assertEqual(
            {
                "status": validation.status,
                "answer_fingerprint": validation.answer_fingerprint,
                "result": validation.result,
                "attempt_count": validation.attempt_count,
                "last_attempt_at": validation.last_attempt_at,
                "next_run_at": validation.next_run_at,
                "claimed_at": validation.claimed_at,
                "claim_expires_at": validation.claim_expires_at,
                "noted_result_fingerprint": validation.noted_result_fingerprint,
                "noted_at": validation.noted_at,
                "updated_at": validation.updated_at,
            },
            expected_persisted_state,
        )
        self.assertFalse(Note.objects.filter(membership_request=membership_request, username=CUSTOS).exists())
        self.assertIn(
            f"dry-run: would validate request ID {membership_request.pk} via --request-id",
            output,
        )
        self.assertIn(
            f"dry-run: note preview for request ID {membership_request.pk} via --request-id",
            output,
        )
        self.assertIn(
            f"dry-run: real run would write note for request ID {membership_request.pk} via --request-id",
            output,
        )
        self.assertIn("Mirror validation summary", output)
        self.assertIn("Domain responds: ✓ reachable", output)
        self.assertIn("Mirror timestamp is current: ✓ up-to-date", output)
        self.assertIn("AlmaLinux mirror network registration: ✓ registered", output)
        self.assertIn(
            "GitHub pull request is valid: ✓ valid",
            output,
        )
        self.assertIn(
            "debug: domain target=https://mirror.example.org result=reachable",
            output,
        )
        self.assertIn(
            "debug: mirror targets=https://mirror.example.org/TIME, https://mirror.example.org/almalinux/TIME result=up_to_date",
            output,
        )
        self.assertIn(
            "debug: AlmaLinux mirror network target=https://raw.githubusercontent.com/AlmaLinux/mirrors/refs/heads/master/mirrors.d/mirror.example.org.yml result=registered",
            output,
        )
        self.assertIn(
            "debug: GitHub target=https://github.com/AlmaLinux/mirrors/pull/123 diff=https://github.com/AlmaLinux/mirrors/pull/123.diff result=valid",
            output,
        )
        self.assertGreaterEqual(bound_get_mock.call_count, 3)
        self.assertGreaterEqual(get_mock.call_count, 3)

        bound_urls = [mock_call.args[0] for mock_call in bound_get_mock.call_args_list]
        self.assertIn("https://mirror.example.org", bound_urls)
        self.assertIn("https://mirror.example.org/TIME", bound_urls)
        self.assertIn("https://mirror.example.org/almalinux/TIME", bound_urls)

        requested_urls = [mock_call.args[0] for mock_call in get_mock.call_args_list]
        self.assertIn(self._mirror_network_lookup_url("mirror.example.org"), requested_urls)
        self.assertIn("https://github.com/AlmaLinux/mirrors/pull/123", requested_urls)
        self.assertIn("https://github.com/AlmaLinux/mirrors/pull/123.diff", requested_urls)

    def test_command_request_id_dry_run_shows_note_preview_and_real_path_note_decision_for_retryable_result(self) -> None:
        membership_request = self._create_user_request()

        def retryable_requests_get(url: str, **kwargs) -> _FakeResponse:
            _ = kwargs
            if url == "https://github.com/AlmaLinux/mirrors/pull/123":
                return _FakeResponse(status_code=503)
            return self._requests_get(url, **kwargs)

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=retryable_requests_get,
                autospec=True,
            ),
        ):
            output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
                "--dry-run",
            )

        self.assertIn(
            f"dry-run: would validate request ID {membership_request.pk} via --request-id",
            output,
        )
        self.assertIn(
            f"dry-run: note preview for request ID {membership_request.pk} via --request-id",
            output,
        )
        self.assertIn(
            f"dry-run: real run would not write note for request ID {membership_request.pk} via --request-id",
            output,
        )
        self.assertIn("Mirror validation summary", output)
        self.assertIn("Domain responds: ✓ reachable", output)
        self.assertIn("Mirror timestamp is current: ✓ up-to-date", output)
        self.assertIn("AlmaLinux mirror network registration: ✓ registered", output)
        self.assertIn("GitHub pull request is valid: ? retryable upstream failure (503)", output)
        self.assertIn(
            "debug: GitHub target=https://github.com/AlmaLinux/mirrors/pull/123 result=retryable_upstream_failure",
            output,
        )
        self.assertFalse(Note.objects.filter(membership_request=membership_request, username=CUSTOS).exists())
        self.assertFalse(MirrorMembershipValidation.objects.filter(membership_request=membership_request).exists())

    def test_command_request_id_dry_run_shows_note_preview_when_matching_note_already_exists(self) -> None:
        membership_request = self._create_user_request()
        with self.captureOnCommitCallbacks(execute=True):
            record_membership_request_created(
                membership_request=membership_request,
                actor_username="alice",
                send_submitted_email=False,
            )

        with (
            patch("core.mirror_membership_validation._bound_http_get", side_effect=self._bound_http_get, autospec=True),
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            first_output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )
            dry_run_output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
                "--dry-run",
            )

        self.assertIn(f"mirror_validation.wrote_note_direct: {membership_request.pk}", first_output)
        self.assertEqual(Note.objects.filter(membership_request=membership_request, username=CUSTOS).count(), 1)
        self.assertIn(
            f"dry-run: would validate request ID {membership_request.pk} via --request-id",
            dry_run_output,
        )
        self.assertIn(
            f"dry-run: note preview for request ID {membership_request.pk} via --request-id",
            dry_run_output,
        )
        self.assertIn(
            f"dry-run: real run would not write note for request ID {membership_request.pk} via --request-id",
            dry_run_output,
        )
        self.assertIn("Mirror validation summary", dry_run_output)
        self.assertIn("Domain responds: ✓ reachable", dry_run_output)
        self.assertIn("Mirror timestamp is current: ✓ up-to-date", dry_run_output)
        self.assertIn("AlmaLinux mirror network registration: ✓ registered", dry_run_output)
        self.assertIn("GitHub pull request is valid: ✓ valid", dry_run_output)
        self.assertEqual(Note.objects.filter(membership_request=membership_request, username=CUSTOS).count(), 1)

    def test_command_request_id_rejects_nonexistent_request_id(self) -> None:
        with self.assertRaisesMessage(CommandError, "membership request ID 999999 does not exist"):
            call_command("membership_mirror_validation", "--request-id", "999999")

    def test_command_request_id_rejects_non_mirror_request_id(self) -> None:
        membership_request = self._create_user_request(
            membership_type_id="individual",
            responses=[{"Contributions": "Docs"}],
        )

        with self.assertRaisesMessage(
            CommandError,
            f"membership request ID {membership_request.pk} is not a mirror membership request",
        ):
            call_command("membership_mirror_validation", "--request-id", str(membership_request.pk))

    def test_command_request_id_redacts_failure_path_debug_output(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="https://user:secret@mirror.example.org:badport/private/token123/?token=secret",
                pull_request="https://user:secret@github.com/AlmaLinux/infra/pull/123/private?token=secret",
            ),
        )
        with (
            patch("core.mirror_membership_validation._bound_http_get", autospec=True) as bound_get_mock,
            patch("core.mirror_membership_validation.requests.get", autospec=True) as get_mock,
        ):
            output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )

        validation = MirrorMembershipValidation.objects.get(membership_request=membership_request)
        self.assertEqual(validation.status, MirrorMembershipValidation.Status.failed_terminal)
        self.assertIn(
            "debug: domain target=https://mirror.example.org result=malformed detail=invalid_http_url",
            output,
        )
        self.assertIn(
            "debug: mirror targets=none result=not_checked detail=domain status was malformed",
            output,
        )
        self.assertIn(
            "debug: AlmaLinux mirror network target=none result=not_checked detail=domain status was malformed",
            output,
        )
        self.assertIn(
            "debug: GitHub target=https://github.com result=invalid_wrong_repo detail=wrong_github_repo",
            output,
        )
        self.assertNotIn("user:secret@", output)
        self.assertNotIn("token=secret", output)
        self.assertNotIn("/private/token123", output)
        self.assertNotIn("/AlmaLinux/infra/pull/123/private", output)
        bound_get_mock.assert_not_called()
        get_mock.assert_not_called()

    def test_command_request_id_redacts_unsafe_target_domain_debug_output(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="https://user:secret@mirror.example.org/private/token123/?token=secret",
            ),
        )
        with (
            patch(
                "core.mirror_membership_validation._bound_http_get",
                side_effect=UnsafeMirrorTargetError(category="private_address"),
                autospec=True,
            ) as bound_get_mock,
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )

        self.assertIn(
            "debug: domain target=https://mirror.example.org result=unsafe_target detail=private_address",
            output,
        )
        self.assertIn(
            "debug: mirror targets=none result=not_checked detail=domain status was unsafe_target",
            output,
        )
        self.assertIn(
            "debug: AlmaLinux mirror network target=none result=not_checked detail=domain status was unsafe_target",
            output,
        )
        self.assertNotIn("user:secret@", output)
        self.assertNotIn("token=secret", output)
        self.assertNotIn("/private/token123", output)
        bound_get_mock.assert_called_once()

    def test_command_request_id_redacts_inaccessible_domain_debug_output(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="https://user:secret@mirror.example.org/private/token123/?token=secret",
            ),
        )
        with (
            patch(
                "core.mirror_membership_validation._bound_http_get",
                side_effect=InaccessibleMirrorTargetError(category="dns_lookup_failed"),
                autospec=True,
            ) as bound_get_mock,
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )

        self.assertIn(
            "debug: domain target=https://mirror.example.org result=inaccessible detail=dns_lookup_failed",
            output,
        )
        self.assertIn(
            "debug: mirror targets=none result=not_checked detail=domain status was inaccessible",
            output,
        )
        self.assertIn(
            "debug: AlmaLinux mirror network target=none result=not_checked detail=domain status was inaccessible",
            output,
        )
        self.assertNotIn("user:secret@", output)
        self.assertNotIn("token=secret", output)
        self.assertNotIn("/private/token123", output)
        bound_get_mock.assert_called_once()

    def test_command_request_id_redacts_retryable_domain_debug_output(self) -> None:
        membership_request = self._create_user_request(
            responses=self._mirror_responses(
                domain="https://user:secret@mirror.example.org/private/token123/?token=secret",
            ),
        )
        with (
            patch(
                "core.mirror_membership_validation._bound_http_get",
                side_effect=requests.exceptions.Timeout(),
                autospec=True,
            ) as bound_get_mock,
            patch(
                "core.mirror_membership_validation.requests.get",
                side_effect=self._requests_get,
                autospec=True,
            ),
        ):
            output = self._call_membership_mirror_validation_command(
                "--request-id",
                str(membership_request.pk),
            )

        self.assertIn(
            "debug: domain target=https://mirror.example.org result=retryable_failure detail=timeout",
            output,
        )
        self.assertIn(
            "debug: mirror targets=none result=not_checked detail=domain status was retryable_failure",
            output,
        )
        self.assertIn(
            "debug: AlmaLinux mirror network target=none result=not_checked detail=domain status was retryable_failure",
            output,
        )
        self.assertNotIn("user:secret@", output)
        self.assertNotIn("token=secret", output)
        self.assertNotIn("/private/token123", output)
        bound_get_mock.assert_called_once()

