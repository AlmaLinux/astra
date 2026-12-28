import datetime
import json
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from python_freeipa import exceptions

from core.models import (
    Election,
    Membership,
    MembershipLog,
    MembershipType,
    Organization,
    RateLimitCounter,
    VotingCredential,
)
from core.tests.utils_test_data import ensure_core_categories, request_with_session
from core.views_settings.account_deletion import (
    settings_account_deletion_cancel_api,
    settings_account_deletion_request_api,
    settings_membership_terminate_api,
)
from core.views_settings.profile import settings_privacy_api
from core.views_settings.shell import settings_detail_api


class SelfServiceMembershipPrivacyTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        cache.clear()
        self.factory = RequestFactory()
        self._agreements_enabled_patcher = patch(
            "core.views_settings.shell.has_enabled_agreements",
            autospec=True,
            return_value=False,
        )
        self._agreements_enabled_patcher.start()
        self.addCleanup(self._agreements_enabled_patcher.stop)
        # The settings payload asks FreeIPA for the OTP tokens and the password policy; neither is under test here.
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]))
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))

    def _auth_user(self, username: str = "alice"):
        return SimpleNamespace(
            is_authenticated=True,
            get_username=lambda: username,
            email=f"{username}@example.org",
            groups_list=[],
            has_perm=lambda _perm: False,
            is_staff=False,
        )

    def _api_post(self, path: str, data: dict[str, str] | None = None, **extra):
        request = self.factory.post(path, data=data or {}, **extra)
        request_with_session(request)
        request.user = self._auth_user("alice")
        return request

    def _terminate_request(self, data: dict[str, str], **extra):
        return self._api_post(
            reverse("api-settings-membership-terminate", kwargs={"membership_type_code": "individual"}),
            data,
            **extra,
        )

    def _json(self, response) -> dict[str, object]:
        return json.loads(response.content)

    def _fake_freeipa_user(self, username: str = "alice") -> SimpleNamespace:
        return SimpleNamespace(
            username=username,
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            email=f"{username}@example.org",
            is_authenticated=True,
            groups_list=["almalinux-individual"],
            fas_is_private=False,
            remove_from_group=lambda *, group_name: None,
            _user_data={
                "uid": [username],
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "mail": [f"{username}@example.org"],
                "fasstatusnote": ["US"],
                "fasIsPrivate": [False],
            },
        )

    def _settings_detail(self, tab: str) -> dict[str, object]:
        request = request_with_session(self.factory.get(reverse("api-settings-detail"), {"tab": tab}))
        request.user = self._auth_user("alice")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._fake_freeipa_user()):
            response = settings_detail_api(request)
        self.assertEqual(response.status_code, 200)
        return self._json(response)

    def _create_membership_type(self, *, code: str, name: str, group_cn: str, category_id: str = "individual") -> None:
        MembershipType.objects.update_or_create(
            code=code,
            defaults={
                "name": name,
                "group_cn": group_cn,
                "category_id": category_id,
                "sort_order": 0,
                "enabled": True,
            },
        )

    def _create_active_individual_membership(self, *, group_cn: str = "almalinux-individual") -> None:
        self._create_membership_type(code="individual", name="Individual", group_cn=group_cn)
        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=60),
        )

    def test_profile_tab_no_longer_includes_private_profile_toggle(self) -> None:
        payload = self._settings_detail("profile")

        self.assertNotIn("fasIsPrivate", {field["name"] for field in payload["profile"]["form"]["fields"]})

    def test_membership_termination_api_requires_current_password(self) -> None:
        self._create_active_individual_membership()

        request = self._terminate_request(
            {
                "reason_category": "privacy",
                "reason_text": "Leaving the community for now.",
            }
        )

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth_client,
            patch("core.views_settings.account_deletion.transaction.on_commit", autospec=True, side_effect=lambda callback: callback()),
        ):
            response = settings_membership_terminate_api(request, membership_type_code="individual")

        self.assertEqual(response.status_code, 400)
        payload = self._json(response)
        self.assertFalse(payload["ok"])
        self.assertIn("current_password", payload["errors"])
        reauth_client.assert_not_called()
        self.assertFalse(
            MembershipLog.objects.filter(
                actor_username="alice",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.terminated,
            ).exists()
        )

    def test_membership_termination_api_creates_feedback_log_and_note(self) -> None:
        from core.membership_request_workflow import create_approved_membership_request  # noqa: PLC0415
        from core.models import MembershipTerminationFeedback, Note  # noqa: PLC0415

        self._create_membership_type(
            code="individual",
            name="Individual",
            group_cn="almalinux-individual",
        )
        term_request = create_approved_membership_request(
            actor_username="committee",
            membership_type=MembershipType.objects.get(code="individual"),
            decided_at=timezone.now(),
            target_username="alice",
        )
        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=60),
        )

        ipa_user = self._fake_freeipa_user()
        ipa_user.groups_list = ["almalinux-individual"]

        request = self._terminate_request(
            {
                "reason_category": "privacy",
                "reason_text": "Please remove all committee-only contact paths.",
                "current_password": "correct horse battery staple",
            }
        )

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth_client,
            patch("core.membership.FreeIPAUser.get", autospec=True, return_value=ipa_user),
            patch.object(ipa_user, "remove_from_group", autospec=True),
            patch("core.views_settings.account_deletion.transaction.on_commit", autospec=True, side_effect=lambda callback: callback()),
            patch("core.views_settings.account_deletion.membership_self_terminated.send", autospec=True) as signal_send,
        ):
            response = settings_membership_terminate_api(request, membership_type_code="individual")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        reauth_client.assert_called_once_with("alice", "correct horse battery staple", first_host=None)
        log = MembershipLog.objects.get(
            actor_username="alice",
            target_username="alice",
            membership_type_id="individual",
            action=MembershipLog.Action.terminated,
        )
        feedback = MembershipTerminationFeedback.objects.get(membership_log=log)
        self.assertEqual(feedback.reason_category, MembershipTerminationFeedback.ReasonCategory.privacy)
        self.assertEqual(feedback.reason_text, "Please remove all committee-only contact paths.")
        self.assertIsNotNone(feedback.reason_cleanup_due_at)
        retention_window = feedback.reason_cleanup_due_at - feedback.created_at
        self.assertGreaterEqual(retention_window, datetime.timedelta(days=29, hours=23, minutes=59))
        self.assertLessEqual(retention_window, datetime.timedelta(days=30, minutes=1))
        self.assertFalse(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())
        signal_send.assert_called_once()
        self.assertEqual(signal_send.call_args.kwargs["termination_feedback"], feedback)
        # The committee sees why the member left, but never the free text, which is wiped after 30 days.
        note = Note.objects.get(membership_request=term_request)
        self.assertEqual(note.username, "alice")
        self.assertEqual(note.action["reason_category"], "privacy")
        self.assertIsNone(note.content)

    def test_membership_termination_works_for_a_tier_without_a_freeipa_group(self) -> None:
        self._create_active_individual_membership(group_cn="")

        request = self._terminate_request(
            {"reason_category": "privacy", "reason_text": "", "current_password": "correct horse battery staple"}
        )

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, return_value=True),
            patch("core.views_settings.account_deletion.membership_self_terminated.send", autospec=True),
        ):
            response = settings_membership_terminate_api(request, membership_type_code="individual")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        self.assertFalse(Membership.objects.filter(target_username="alice").exists())

    def test_membership_termination_reauth_outage_is_not_reported_as_a_wrong_password(self) -> None:
        self._create_active_individual_membership()

        request = self._terminate_request(
            {
                "reason_category": "privacy",
                "reason_text": "Need to leave.",
                "current_password": "incorrect",
            },
            REMOTE_ADDR="198.51.100.20",
        )

        reauth_error = requests.exceptions.ConnectionError("reauth down")
        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, side_effect=reauth_error),
            self.assertLogs("core.views_settings", "ERROR") as logs,
        ):
            response = settings_membership_terminate_api(request, membership_type_code="individual")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self._json(response),
            {"ok": False, "errors": {"__all__": ["Unable to verify your current password right now. Please try again later."]}},
        )
        self.assertIn("Reauthentication failed", "\n".join(logs.output))
        self.assertTrue(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())

    def test_membership_termination_reports_partial_failure_after_ipa_removal(self) -> None:
        self._create_active_individual_membership()

        request = self._terminate_request(
            {
                "reason_category": "privacy",
                "reason_text": "Please log and alert on DB failure.",
                "current_password": "correct horse battery staple",
            },
            REMOTE_ADDR="198.51.100.11",
        )

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, return_value=True),
            patch("core.membership.revoke_membership_group_access", autospec=True, return_value=True),
            patch(
                "core.membership.MembershipLog.create_for_termination",
                autospec=True,
                side_effect=RuntimeError("database write failed"),
            ),
            patch("core.views_settings.account_deletion.logger.critical", autospec=True) as critical_log,
        ):
            response = settings_membership_terminate_api(request, membership_type_code="individual")

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            self._json(response),
            {
                "ok": False,
                "error": (
                    "We removed your membership in FreeIPA, but failed to finish recording the change locally. "
                    "Please contact support so we can reconcile it."
                ),
            },
        )
        self.assertTrue(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())
        self.assertTrue(critical_log.called)

    def test_membership_termination_reports_freeipa_revoke_failure(self) -> None:
        self._create_active_individual_membership()

        request = self._terminate_request(
            {"reason_category": "privacy", "reason_text": "", "current_password": "correct horse battery staple"}
        )

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, return_value=True),
            patch("core.membership.revoke_membership_group_access", autospec=True, return_value=False),
        ):
            response = settings_membership_terminate_api(request, membership_type_code="individual")

        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._json(response), {"ok": False, "error": "Failed to remove your membership from FreeIPA."})
        self.assertFalse(MembershipLog.objects.filter(action=MembershipLog.Action.terminated).exists())

    def test_membership_termination_rejects_inactive_membership(self) -> None:
        self._create_membership_type(code="individual", name="Individual", group_cn="almalinux-individual")

        request = self._terminate_request(
            {"reason_category": "privacy", "reason_text": "", "current_password": "correct horse battery staple"}
        )

        with patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth:
            response = settings_membership_terminate_api(request, membership_type_code="individual")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._json(response), {"ok": False, "error": "That membership is no longer active."})
        reauth.assert_not_called()

    def test_membership_termination_is_rate_limited(self) -> None:
        self._create_active_individual_membership()

        request = self._terminate_request(
            {"reason_category": "privacy", "reason_text": "", "current_password": "correct horse battery staple"}
        )

        with (
            patch("core.views_settings.account_deletion._allow_destructive_action", autospec=True, return_value=False) as allow_action,
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth,
        ):
            response = settings_membership_terminate_api(request, membership_type_code="individual")

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            self._json(response),
            {"ok": False, "error": "Too many membership termination attempts. Please try again later."},
        )
        self.assertEqual(allow_action.call_args.kwargs["scope"], "settings_membership_terminate")
        reauth.assert_not_called()
        self.assertTrue(Membership.objects.filter(target_username="alice").exists())

    def test_privacy_deletion_request_submission_creates_single_active_request(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        request = self._api_post(
            reverse("api-settings-account-deletion-request"),
            {
                "reason_category": "privacy",
                "reason_text": "Please delete my account once review is complete.",
                "acknowledge_retained_data": "on",
                "current_password": "correct horse battery staple",
            },
        )

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True),
            patch("core.views_settings.account_deletion.transaction.on_commit", autospec=True, side_effect=lambda callback: callback()),
            patch("core.views_settings.account_deletion.astra_signals.account_deletion_requested.send", autospec=True) as signal_send,
        ):
            first_response = settings_account_deletion_request_api(request)
            second_response = settings_account_deletion_request_api(request)

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(self._json(first_response), {"ok": True, "created": True})
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(self._json(second_response), {"ok": True, "created": False})
        self.assertEqual(AccountDeletionRequest.objects.filter(username="alice").count(), 1)
        deletion_request = AccountDeletionRequest.objects.get(username="alice")
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.pending_review)
        self.assertEqual(deletion_request.reason_category, AccountDeletionRequest.ReasonCategory.privacy)
        self.assertEqual(
            deletion_request.reason_text,
            "Please delete my account once review is complete.",
        )
        self.assertIsNone(deletion_request.reason_cleanup_due_at)
        signal_send.assert_called_once()

    def test_leaving_and_deletion_start_with_no_reason_chosen(self) -> None:
        self._create_active_individual_membership()

        payload = self._settings_detail("privacy")

        forms = {
            "leave": payload["membership"]["active_memberships"][0]["termination_form"],
            "deletion": payload["privacy"]["account_deletion_form"],
        }
        for name, form in forms.items():
            with self.subTest(name):
                reason = next(field for field in form["fields"] if field["name"] == "reason_category")
                self.assertEqual(reason["value"], "")
                self.assertEqual(reason["options"][0], {"value": "", "label": "Choose a reason"})

    def test_an_empty_reason_is_refused_and_creates_nothing(self) -> None:
        from core.models import AccountDeletionRequest, MembershipTerminationFeedback  # noqa: PLC0415

        self._create_active_individual_membership()
        data = {
            "reason_category": "",
            "reason_text": "Please.",
            "acknowledge_retained_data": "on",
            "current_password": "correct horse battery staple",
        }
        requests_by_name = {
            "leave": lambda: settings_membership_terminate_api(
                self._terminate_request(data), membership_type_code="individual"
            ),
            "deletion": lambda: settings_account_deletion_request_api(
                self._api_post(reverse("api-settings-account-deletion-request"), data)
            ),
        }

        for name, send in requests_by_name.items():
            with self.subTest(name), patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth:
                response = send()

                self.assertEqual(response.status_code, 400)
                self.assertEqual(set(self._json(response)["errors"]), {"reason_category"})
                reauth.assert_not_called()

        self.assertTrue(Membership.objects.filter(target_username="alice").exists())
        self.assertFalse(MembershipTerminationFeedback.objects.exists())
        self.assertFalse(AccountDeletionRequest.objects.exists())

    def test_the_stated_retention_is_how_long_a_leaving_reason_is_kept(self) -> None:
        from core.models import MembershipTerminationFeedback  # noqa: PLC0415

        self._create_active_individual_membership(group_cn="")
        stated_days = self._settings_detail("membership")["membership"]["reason_retention_days"]
        request = self._terminate_request(
            {"reason_category": "other", "reason_text": "Moving on.", "current_password": "correct horse battery staple"}
        )

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, return_value=True),
            patch("core.views_settings.account_deletion.membership_self_terminated.send", autospec=True),
        ):
            settings_membership_terminate_api(request, membership_type_code="individual")

        feedback = MembershipTerminationFeedback.objects.get()
        kept = feedback.reason_cleanup_due_at - feedback.created_at
        self.assertEqual(stated_days, round(kept / datetime.timedelta(days=1)))

    def test_the_stated_retention_of_a_deletion_reason_starts_when_the_request_closes(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        stated_days = self._settings_detail("privacy")["privacy"]["reason_retention_days"]
        deletion_request = AccountDeletionRequest.objects.create(
            username="alice",
            status=AccountDeletionRequest.Status.pending_review,
            reason_category=AccountDeletionRequest.ReasonCategory.privacy,
            reason_text="Please.",
        )
        self.assertIsNone(deletion_request.reason_cleanup_due_at)

        deletion_request.status = AccountDeletionRequest.Status.rejected
        deletion_request.save()

        kept = deletion_request.reason_cleanup_due_at - timezone.now()
        self.assertEqual(stated_days, round(kept / datetime.timedelta(days=1)))

    def test_account_deletion_request_requires_acknowledgement(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        request = self._api_post(
            reverse("api-settings-account-deletion-request"),
            {"reason_category": "privacy", "reason_text": "", "current_password": "correct horse battery staple"},
        )

        with patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth:
            response = settings_account_deletion_request_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("acknowledge_retained_data", self._json(response)["errors"])
        reauth.assert_not_called()
        self.assertFalse(AccountDeletionRequest.objects.filter(username="alice").exists())

    def test_account_deletion_request_is_rate_limited(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        request = self._api_post(
            reverse("api-settings-account-deletion-request"),
            {
                "reason_category": "privacy",
                "reason_text": "",
                "acknowledge_retained_data": "on",
                "current_password": "correct horse battery staple",
            },
        )

        with (
            patch("core.views_settings.account_deletion._allow_destructive_action", autospec=True, return_value=False) as allow_action,
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth,
        ):
            response = settings_account_deletion_request_api(request)

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            self._json(response),
            {"ok": False, "error": "Too many account deletion requests. Please try again later."},
        )
        self.assertEqual(allow_action.call_args.kwargs["scope"], "settings_account_deletion_request")
        reauth.assert_not_called()
        self.assertFalse(AccountDeletionRequest.objects.filter(username="alice").exists())

    # The password-guess budgets would trip first and hide the per-action limit.
    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=50, AUTH_RATE_LIMIT_LOGIN_LIMIT=50)
    def test_password_guessing_through_the_destructive_actions_is_cut_off(self) -> None:
        self._create_active_individual_membership()
        fields = {"reason_category": "privacy", "reason_text": "", "current_password": "guess"}
        for label, limit, call in (
            (
                "termination",
                5,
                lambda: settings_membership_terminate_api(
                    self._terminate_request(fields), membership_type_code="individual"
                ),
            ),
            (
                "account deletion",
                3,
                lambda: settings_account_deletion_request_api(
                    self._api_post(
                        reverse("api-settings-account-deletion-request"),
                        fields | {"acknowledge_retained_data": "on"},
                    )
                ),
            ),
        ):
            with (
                self.subTest(label),
                patch(
                    "core.views_settings._helpers.get_freeipa_client",
                    autospec=True,
                    side_effect=exceptions.InvalidSessionPassword("bad password", 401),
                ) as reauth,
            ):
                cache.clear()
                # Each action starts with fresh password-guess counters.
                RateLimitCounter.objects.all().delete()
                statuses = [call().status_code for _ in range(limit + 1)]

                self.assertEqual(statuses, [400] * limit + [429])
                self.assertEqual(reauth.call_count, limit)

    def test_a_deletion_request_that_lands_during_the_password_check_is_not_duplicated(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        def _other_tab_wins(*_args: object, **_kwargs: object) -> None:
            AccountDeletionRequest.objects.create(
                username="alice",
                status=AccountDeletionRequest.Status.pending_review,
                reason_category=AccountDeletionRequest.ReasonCategory.privacy,
            )

        request = self._api_post(
            reverse("api-settings-account-deletion-request"),
            {"reason_category": "privacy", "acknowledge_retained_data": "on", "current_password": "pw"},
        )

        with patch("core.views_settings._helpers.get_freeipa_client", autospec=True, side_effect=_other_tab_wins):
            response = settings_account_deletion_request_api(request)

        self.assertEqual(self._json(response), {"ok": True, "created": False})
        self.assertEqual(AccountDeletionRequest.objects.filter(username="alice").count(), 1)

    def test_account_deletion_request_existing_active_request_short_circuits_before_reauth(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        AccountDeletionRequest.objects.create(
            username="alice",
            status=AccountDeletionRequest.Status.pending_review,
            reason_category=AccountDeletionRequest.ReasonCategory.privacy,
            reason_text="Already pending.",
        )

        request = self._api_post(
            reverse("api-settings-account-deletion-request"),
            {
                "reason_category": "privacy",
                "reason_text": "Please do not burn a new token.",
                "acknowledge_retained_data": "on",
                "current_password": "correct horse battery staple",
            },
            REMOTE_ADDR="198.51.100.12",
        )

        with (
            patch("core.views_settings.account_deletion._allow_destructive_action", autospec=True, return_value=True) as allow_action,
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, return_value=True) as reauth,
        ):
            response = settings_account_deletion_request_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True, "created": False})
        self.assertEqual(AccountDeletionRequest.objects.filter(username="alice").count(), 1)
        allow_action.assert_not_called()
        reauth.assert_not_called()

    def test_account_deletion_request_cancel_allows_user_to_close_pending_request(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        deletion_request = AccountDeletionRequest.objects.create(
            username="alice",
            status=AccountDeletionRequest.Status.pending_review,
            reason_category=AccountDeletionRequest.ReasonCategory.privacy,
            reason_text="Please cancel this pending request.",
        )

        request = self._api_post(reverse("api-settings-account-deletion-cancel"))

        with (
            patch("core.views_settings.account_deletion.transaction.on_commit", autospec=True, side_effect=lambda callback: callback()),
            patch("core.views_settings.account_deletion.astra_signals.account_deletion_cancelled.send", autospec=True) as signal_send,
        ):
            response = settings_account_deletion_cancel_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        deletion_request.refresh_from_db()
        self.assertEqual(deletion_request.status, AccountDeletionRequest.Status.cancelled)
        self.assertIsNotNone(deletion_request.reason_cleanup_due_at)
        signal_send.assert_called_once()

    def test_account_deletion_request_cancel_without_pending_request_is_not_found(self) -> None:
        response = settings_account_deletion_cancel_api(
            self._api_post(reverse("api-settings-account-deletion-cancel"))
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self._json(response),
            {"ok": False, "error": "There is no pending account deletion request to cancel."},
        )

    def test_account_deletion_request_cancel_reports_integrity_error(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        AccountDeletionRequest.objects.create(
            username="alice",
            status=AccountDeletionRequest.Status.pending_review,
            reason_category=AccountDeletionRequest.ReasonCategory.privacy,
            reason_text="",
        )

        with patch.object(AccountDeletionRequest, "save", autospec=True, side_effect=IntegrityError("conflict")):
            response = settings_account_deletion_cancel_api(
                self._api_post(reverse("api-settings-account-deletion-cancel"))
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            self._json(response),
            {"ok": False, "error": "Unable to cancel your account deletion request right now."},
        )

    def test_account_deletion_request_reauth_outage_is_not_reported_as_a_wrong_password(self) -> None:
        request = self._api_post(
            reverse("api-settings-account-deletion-request"),
            {
                "reason_category": "privacy",
                "reason_text": "Please delete my account.",
                "acknowledge_retained_data": "on",
                "current_password": "incorrect",
            },
            REMOTE_ADDR="198.51.100.21",
        )

        reauth_error = requests.exceptions.ConnectionError("reauth down")
        with (
            patch("core.views_settings.account_deletion._allow_destructive_action", autospec=True, return_value=True),
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, side_effect=reauth_error),
            self.assertLogs("core.views_settings", "ERROR") as logs,
        ):
            response = settings_account_deletion_request_api(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self._json(response),
            {"ok": False, "errors": {"__all__": ["Unable to verify your current password right now. Please try again later."]}},
        )
        self.assertIn("Reauthentication failed", "\n".join(logs.output))

    def test_privacy_tab_shows_manual_review_warnings_for_representatives_and_elections(self) -> None:
        Organization.objects.create(name="Example Org", representative="alice")
        election = Election.objects.create(
            name="Board 2026",
            description="",
            start_datetime=timezone.now() - datetime.timedelta(days=1),
            end_datetime=timezone.now() + datetime.timedelta(days=1),
            number_of_seats=1,
            quorum=10,
            status=Election.Status.open,
        )
        VotingCredential.objects.create(
            election=election,
            freeipa_username="alice",
            public_id="public-id",
            weight=1,
        )

        warnings = " ".join(self._settings_detail("privacy")["privacy"]["privacy_warnings"]).lower()

        self.assertIn("manual review", warnings)
        self.assertIn("organization representative", warnings)
        self.assertIn("election", warnings)

    def test_privacy_tab_hides_live_deletion_form_when_request_is_active(self) -> None:
        from core.models import AccountDeletionRequest  # noqa: PLC0415

        AccountDeletionRequest.objects.create(
            username="alice",
            status=AccountDeletionRequest.Status.pending_review,
            reason_category=AccountDeletionRequest.ReasonCategory.privacy,
            reason_text="Already pending.",
        )

        payload = self._settings_detail("privacy")

        self.assertEqual(payload["active_tab"], "privacy")
        self.assertIsNotNone(payload["privacy"]["active_deletion_request"])
        self.assertEqual(payload["privacy"]["active_deletion_request"]["status"], "pending_review")

    def test_privacy_toggle_save_does_not_require_country_code(self) -> None:
        request = self._api_post(reverse("api-settings-privacy"), {"fasIsPrivate": "on"})
        user_without_country = self._fake_freeipa_user()
        user_without_country._user_data.pop("fasstatusnote", None)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=user_without_country),
            patch("core.views_settings._helpers._update_user_attrs", autospec=True, return_value=([], True)) as update_attrs,
        ):
            response = settings_privacy_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True, "changed": True, "skipped_fields": []})
        update_attrs.assert_called_once()
        self.assertEqual(update_attrs.call_args.kwargs["setattrs"], ["fasIsPrivate=TRUE"])

    def test_privacy_toggle_without_changes_does_not_write_freeipa(self) -> None:
        request = self._api_post(reverse("api-settings-privacy"), {})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._fake_freeipa_user()),
            patch("core.views_settings._helpers._update_user_attrs", autospec=True) as update_attrs,
        ):
            response = settings_privacy_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True, "changed": False, "skipped_fields": []})
        update_attrs.assert_not_called()

    def test_privacy_toggle_reports_field_freeipa_refused(self) -> None:
        request = self._api_post(reverse("api-settings-privacy"), {"fasIsPrivate": "on"})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._fake_freeipa_user()),
            patch(
                "core.views_settings._helpers._update_user_attrs",
                autospec=True,
                return_value=(["fasIsPrivate"], False),
            ),
        ):
            response = settings_privacy_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True, "changed": False, "skipped_fields": ["fasIsPrivate"]})

    def test_selfservice_post_apis_reject_get(self) -> None:
        views = {
            "privacy": lambda request: settings_privacy_api(request),
            "account deletion request": lambda request: settings_account_deletion_request_api(request),
            "account deletion cancel": lambda request: settings_account_deletion_cancel_api(request),
            "membership terminate": lambda request: settings_membership_terminate_api(
                request, membership_type_code="individual"
            ),
        }
        for name, view in views.items():
            with self.subTest(view=name):
                request = self.factory.get("/api/v1/settings/")
                request_with_session(request)
                request.user = self._auth_user("alice")

                response = view(request)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(self._json(response), {"ok": False, "error": "Method not allowed."})

    def test_settings_shell_uses_password_only_confirmation_copy(self) -> None:
        self._create_active_individual_membership()

        payload = self._settings_detail("privacy")
        account_deletion_fields = payload["privacy"]["account_deletion_form"]["fields"]
        membership_fields = payload["membership"]["active_memberships"][0]["termination_form"]["fields"]
        self.assertIn("current_password", {field["name"] for field in account_deletion_fields})
        self.assertIn("current_password", {field["name"] for field in membership_fields})

    def test_selfservice_lifecycle_cleanup_clears_due_reason_text(self) -> None:
        from core.models import AccountDeletionRequest, MembershipTerminationFeedback  # noqa: PLC0415

        self._create_membership_type(
            code="individual",
            name="Individual",
            group_cn="almalinux-individual",
        )
        log = MembershipLog.objects.create(
            actor_username="alice",
            target_username="alice",
            membership_type_id="individual",
            action=MembershipLog.Action.terminated,
            expires_at=timezone.now(),
        )
        feedback = MembershipTerminationFeedback.objects.create(
            membership_log=log,
            reason_category=MembershipTerminationFeedback.ReasonCategory.privacy,
            reason_text="Remove the free text after the cleanup window.",
            reason_cleanup_due_at=timezone.now() - datetime.timedelta(hours=1),
        )
        deletion_request = AccountDeletionRequest.objects.create(
            username="alice",
            status=AccountDeletionRequest.Status.cancelled,
            reason_category=AccountDeletionRequest.ReasonCategory.privacy,
            reason_text="This free text should also be cleared.",
            reason_cleanup_due_at=timezone.now() - datetime.timedelta(hours=1),
        )

        call_command("selfservice_lifecycle_cleanup", "--dry-run")
        feedback.refresh_from_db()
        deletion_request.refresh_from_db()
        self.assertNotEqual(feedback.reason_text, "")
        self.assertNotEqual(deletion_request.reason_text, "")

        with self.assertLogs("core.management.commands.selfservice_lifecycle_cleanup", level="INFO") as logs:
            call_command("selfservice_lifecycle_cleanup")

        feedback.refresh_from_db()
        deletion_request.refresh_from_db()
        self.assertEqual(feedback.reason_text, "")
        self.assertIsNotNone(feedback.reason_text_cleared_at)
        self.assertEqual(deletion_request.reason_text, "")
        self.assertIsNotNone(deletion_request.reason_text_cleared_at)
        self.assertTrue(
            any("Cleared" in line for line in logs.output),
            f"Expected a cleanup summary log, got: {logs.output}",
        )
