import json
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pyotp
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from post_office.models import EmailTemplate
from python_freeipa import exceptions

from core.account_security import send_account_security_notice
from core.freeipa.user import FreeIPAUser
from core.models import IPAUser
from core.templated_email import configured_email_template_names
from core.tests.test_views_selfservice_otp import FREEIPA_TEST_SETTINGS, _SettingsRequestMixin
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users, ssh_public_key
from core.tokens import make_settings_email_validation_token
from core.views_settings.email_validation import settings_email_validate_api
from core.views_settings.otp import (
    settings_otp_confirm_api,
    settings_otp_delete_api,
    settings_otp_disable_api,
    settings_otp_enable_api,
)
from core.views_settings.password import settings_password_api
from core.views_settings.profile import settings_emails_api, settings_keys_api


def _alice(mail: str = "alice@example.org") -> FreeIPAUser:
    return FreeIPAUser(
        "alice",
        {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "mail": [mail], "fasstatusnote": ["US"]},
    )


def _alice_with(user_data: dict[str, list[str]]) -> FreeIPAUser:
    return FreeIPAUser(
        "alice",
        {"uid": ["alice"], "givenname": ["Alice"], "sn": ["Test"], "mail": ["alice@example.org"], **user_data},
    )


@contextmanager
def _captured_notices(current_mail: str | None = "alice@example.org") -> Iterator[MagicMock]:
    """Capture queued security notices; the account's address of record is `current_mail`.

    With None the caller already patches `FreeIPAUser.get` to supply the account.
    """
    with ExitStack() as stack:
        if current_mail is not None:
            stack.enter_context(
                patch("core.email_context.FreeIPAUser.get", autospec=True, return_value=_alice(current_mail))
            )
        yield stack.enter_context(patch("core.account_security.queue_templated_email", autospec=True))


def _recipients(queued: MagicMock) -> list[str]:
    return sorted(address for call in queued.call_args_list for address in call.kwargs["recipients"])


class AccountSecurityTemplateTests(TestCase):
    def test_notice_template_is_seeded_and_protected_from_deletion(self) -> None:
        self.assertIn(settings.ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME, configured_email_template_names())
        self.assertTrue(EmailTemplate.objects.filter(name=settings.ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME).exists())


@override_settings(**FREEIPA_TEST_SETTINGS)
class SettingsChangeNoticeTests(_SettingsRequestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        patcher = patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _keys_request(self, ssh: str) -> object:
        return self._post({"fasGPGKeyId": "", "ipasshpubkey": ssh})

    def test_saved_key_change_notifies_the_current_primary_address(self) -> None:
        fu = _alice_with({"fasstatusnote": ["US"], "ipasshpubkey": []})

        with (
            _captured_notices() as queued,
            patch_freeipa_users(fu),
            patch("core.views_settings._helpers._update_user_attrs", autospec=True, return_value=([], True)),
        ):
            response = settings_keys_api(self._keys_request(ssh_public_key("alice@example")))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_recipients(queued), ["alice@example.org"])
        call = queued.call_args.kwargs
        self.assertEqual(call["template_name"], settings.ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME)
        self.assertIn("SSH or GPG keys", call["context"]["change"])

    def test_unchanged_or_failed_key_save_sends_no_notice(self) -> None:
        fu = _alice_with({"fasstatusnote": ["US"], "ipasshpubkey": [ssh_public_key("alice@example")]})
        for name, update in (
            ("unchanged", patch("core.views_settings._helpers._update_user_attrs", autospec=True, return_value=([], False))),
            ("failed", patch("core.views_settings._helpers._update_user_attrs", autospec=True, side_effect=RuntimeError("boom"))),
        ):
            with self.subTest(name), _captured_notices() as queued, update, patch_freeipa_users(fu):
                settings_keys_api(self._keys_request(ssh_public_key("other@example")))

            queued.assert_not_called()

    def test_a_failing_notice_does_not_fail_the_saved_change(self) -> None:
        fu = _alice_with({"fasstatusnote": ["US"], "ipasshpubkey": []})

        with (
            _captured_notices() as queued,
            patch_freeipa_users(fu),
            patch("core.views_settings._helpers._update_user_attrs", autospec=True, return_value=([], True)),
        ):
            queued.side_effect = EmailTemplate.DoesNotExist("gone")
            response = settings_keys_api(self._keys_request(ssh_public_key("alice@example")))

        self.assertEqual(response.status_code, 200)

    def test_password_change_notifies_only_when_it_succeeds(self) -> None:
        data = {"current_password": "old", "new_password": "Newpassw0rd!x", "confirm_new_password": "Newpassw0rd!x"}
        fu = _alice_with({"fasstatusnote": ["US"]})
        for error, expect_notice in ((None, True), (exceptions.PWChangeInvalidPassword("bad", 400), False)):
            with self.subTest(error=error):
                with (
                    _captured_notices() as queued,
                    patch_freeipa_users(fu),
                    patch("core.forms_security.password_min_length", autospec=True, return_value=None),
                    patch("core.views_settings.password.build_freeipa_client", autospec=True) as build,
                ):
                    build.return_value.change_password.side_effect = error
                    settings_password_api(self._post(data))

                self.assertEqual(_recipients(queued), ["alice@example.org"] if expect_notice else [])

    def test_a_database_error_while_coalescing_does_not_report_the_change_as_failed(self) -> None:
        data = {"current_password": "old", "new_password": "Newpassw0rd!x", "confirm_new_password": "Newpassw0rd!x"}
        with (
            _captured_notices() as queued,
            patch_freeipa_users(_alice_with({"fasstatusnote": ["US"]})),
            patch("core.forms_security.password_min_length", autospec=True, return_value=None),
            patch("core.views_settings.password.build_freeipa_client", autospec=True),
            patch("core.account_security.allow_request", autospec=True, side_effect=DatabaseError("gone")),
            self.assertLogs("core.account_security", level="ERROR"),
        ):
            response = settings_password_api(self._post(data))

        self.assertEqual(json.loads(response.content), {"ok": True})
        queued.assert_not_called()

    def test_password_change_drops_the_directory_list_that_holds_the_old_password_date(self) -> None:
        cache.set("freeipa_users_all", [{"uid": ["alice"]}])
        data = {"current_password": "old", "new_password": "Newpassw0rd!x", "confirm_new_password": "Newpassw0rd!x"}
        with (
            _captured_notices(),
            patch_freeipa_users(_alice_with({"fasstatusnote": ["US"]})),
            patch("core.forms_security.password_min_length", autospec=True, return_value=None),
            patch("core.views_settings.password.build_freeipa_client", autospec=True),
        ):
            settings_password_api(self._post(data))

        self.assertIsNone(cache.get("freeipa_users_all"))

    def test_otp_token_changes_notify_the_owner(self) -> None:
        secret = pyotp.random_base32()
        request = self._post({"confirm-code": pyotp.TOTP(secret).now()})
        request.session["_otp_pending"] = {"secret": secret, "description": "", "issued_at": time.time()}
        fu = _alice_with({"fasstatusnote": ["US"]})
        with (
            _captured_notices() as queued,
            patch_freeipa_users(fu),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True),
            override_settings(OTP_ENROLMENT_MAX_AGE_SECONDS=600),
        ):
            response = settings_otp_confirm_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_recipients(queued), ["alice@example.org"])
        self.assertIn("OTP token was added", queued.call_args.kwargs["context"]["change"])

        for view in (
            settings_otp_enable_api,
            settings_otp_disable_api,
            settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                with (
                    _captured_notices() as queued,
                    patch_freeipa_users(fu),
                    patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True) as get_client,
                    patch(
                        "core.freeipa.user.FreeIPAUser.otp_tokens",
                        autospec=True,
                        return_value=[{"ipatokenuniqueid": ["t1"]}, {"ipatokenuniqueid": ["t2"]}],
                    ),
                    patch("core.views_settings._helpers.get_freeipa_client", autospec=True),
                ):
                    response = view(self._post({"token": "t1", "password": "pw"}))

                self.assertEqual(response.status_code, 200, get_client.mock_calls)
                self.assertEqual(_recipients(queued), ["alice@example.org"])

    def test_failed_otp_token_action_sends_no_notice(self) -> None:
        fu = _alice_with({"fasstatusnote": ["US"]})
        with (
            _captured_notices() as queued,
            patch_freeipa_users(fu),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[{"ipatokenuniqueid": ["t1"]}]),
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, side_effect=exceptions.Unauthorized("no", 401)),
        ):
            response = settings_otp_delete_api(self._post({"token": "t1", "password": "wrong"}))

        self.assertEqual(response.status_code, 400)
        queued.assert_not_called()

    def test_the_31st_key_change_in_an_hour_is_refused_before_any_freeipa_write(self) -> None:
        fu = _alice_with({"fasstatusnote": ["US"], "ipasshpubkey": []})
        with (
            _captured_notices(),
            patch_freeipa_users(fu),
            patch("core.views_settings._helpers._update_user_attrs", autospec=True, return_value=([], True)) as update,
        ):
            statuses = [
                settings_keys_api(self._keys_request(ssh_public_key(f"alice{index}@example"))).status_code
                for index in range(31)
            ]

        self.assertEqual(statuses, [200] * 30 + [429])
        self.assertEqual(update.call_count, 30)

    def test_otp_token_actions_draw_on_the_same_write_budget(self) -> None:
        fu = _alice_with({"fasstatusnote": ["US"]})
        with (
            _captured_notices(),
            patch_freeipa_users(fu),
            override_settings(AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT=2),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True) as get_client,
            patch(
                "core.freeipa.user.FreeIPAUser.otp_tokens",
                autospec=True,
                return_value=[{"ipatokenuniqueid": ["t1"]}, {"ipatokenuniqueid": ["t2"]}],
            ),
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True),
        ):
            statuses = [
                settings_otp_delete_api(self._post({"token": "t1", "password": "pw"})).status_code for _ in range(3)
            ]

        self.assertEqual(statuses, [200, 200, 429])
        self.assertEqual(get_client.call_count, 2)


class NoticeCoalescingTests(TestCase):
    def test_a_burst_of_identical_notices_sends_one_email(self) -> None:
        with _captured_notices() as queued:
            for _ in range(10):
                send_account_security_notice(username="alice", change="A new OTP token was added to your account.")
            send_account_security_notice(username="alice", change="An OTP token on your account was deleted.")
            send_account_security_notice(username="bob", change="A new OTP token was added to your account.")

        self.assertEqual(queued.call_count, 3)


@override_settings(**FREEIPA_TEST_SETTINGS, SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
class EmailChangeNoticeTests(_SettingsRequestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        patcher = patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _validate(self, attr: str, value: str, *, old_mail: str = "old@example.org") -> tuple[int, MagicMock]:
        token = make_settings_email_validation_token({"u": "alice", "a": attr, "v": value})
        request = self._post({"token": token})
        fu = _alice_with({"mail": [old_mail], "fasstatusnote": ["US"]})
        with (
            # FreeIPA's cache may still answer with the old address right after the update.
            _captured_notices(old_mail) as queued,
            patch_freeipa_users(fu),
            patch("core.views_settings.email_validation._update_user_attrs", autospec=True, return_value=([], True)),
        ):
            response = settings_email_validate_api(request)
        return response.status_code, queued

    def test_applying_a_primary_email_validation_notifies_both_old_and_new_addresses(self) -> None:
        status, queued = self._validate("mail", "new@example.org")

        self.assertEqual(status, 200)
        self.assertEqual(_recipients(queued), ["new@example.org", "old@example.org"])
        change = queued.call_args.kwargs["context"]["change"]
        self.assertIn("old@example.org", change)
        self.assertIn("new@example.org", change)

    def test_applying_a_bugzilla_email_validation_notifies_the_primary_address(self) -> None:
        status, queued = self._validate("fasRHBZEmail", "bz@example.org")

        self.assertEqual(status, 200)
        self.assertEqual(_recipients(queued), ["old@example.org"])
        self.assertIn("bz@example.org", queued.call_args.kwargs["context"]["change"])

    def test_primary_email_applied_directly_from_the_verified_bugzilla_address_notifies_the_old_address(self) -> None:
        fu = _alice_with({"mail": ["old@example.org"], "fasRHBZEmail": ["bz@example.org"], "fasstatusnote": ["US"]})
        request = self._post({"mail": "bz@example.org", "fasRHBZEmail": "bz@example.org"})

        with (
            _captured_notices("old@example.org") as queued,
            patch_freeipa_users(fu),
            patch("core.views_settings.profile._update_user_attrs", autospec=True, return_value=([], True)),
        ):
            response = settings_emails_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_recipients(queued), ["bz@example.org", "old@example.org"])

    def test_requesting_an_email_change_sends_no_notice_until_it_is_applied(self) -> None:
        fu = _alice_with({"mail": ["old@example.org"], "fasRHBZEmail": [""], "fasstatusnote": ["US"]})
        request = self._post({"mail": "new@example.org", "fasRHBZEmail": ""})

        with (
            _captured_notices("old@example.org") as queued,
            patch_freeipa_users(fu),
            patch("core.views_settings.profile._send_email_validation_email", autospec=True),
        ):
            response = settings_emails_api(request)

        self.assertEqual(response.status_code, 200)
        queued.assert_not_called()


class AdminEmailChangeNoticeTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        ContentType.objects.get_for_model(IPAUser)

    def _save(self, *, new_email: str) -> MagicMock:
        admin_user = FreeIPAUser(
            "alex",
            {"uid": ["alex"], "givenname": ["Alex"], "sn": ["Admin"], "mail": ["alex@example.org"], "memberof_group": ["admins"]},
        )
        login_as_freeipa(self.client, "alex")
        with (
            patch_freeipa_users(admin_user),
            _captured_notices(None) as queued,
            patch(
                "core.freeipa.user.with_freeipa_service_client_retry",
                side_effect=lambda _get, fn: fn(MagicMock(otptoken_find=MagicMock(return_value={"result": []}))),
            ),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=None),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[SimpleNamespace(cn="admins")]),
        ):
            self.client.post(
                reverse("admin:core_ipauser_change", args=["alex"]),
                data={
                    "username": "alex",
                    "first_name": "Alex",
                    "last_name": "Admin",
                    "email": new_email,
                    "is_active": "on",
                    "groups": ["admins"],
                    "_save": "Save",
                },
            )
        return queued

    def test_admin_changing_a_users_email_notifies_the_old_address(self) -> None:
        queued = self._save(new_email="changed@example.org")

        self.assertIn("alex@example.org", _recipients(queued))

    def test_admin_save_without_an_email_change_sends_no_notice(self) -> None:
        queued = self._save(new_email="alex@example.org")

        queued.assert_not_called()


class ExpiredPasswordChangeNoticeTests(TestCase):
    def test_the_anonymous_password_change_notifies_only_when_it_succeeds(self) -> None:
        data = {
            "username": "alice",
            "current_password": "old",
            "new_password": "Newpassw0rd!x",
            "confirm_new_password": "Newpassw0rd!x",
        }
        for error, expect_notice in (
            (None, True),
            (exceptions.PWChangeInvalidPassword("bad", 400), False),
            (exceptions.PWChangePolicyError("policy", 400), False),
        ):
            with self.subTest(error=error):
                with (
                    _captured_notices() as queued,
                    patch("core.forms_security.password_min_length", autospec=True, return_value=None),
                    patch("core.views_auth.build_freeipa_client", autospec=True) as build,
                ):
                    build.return_value.change_password.side_effect = error
                    self.client.post(reverse("api-password-expired"), data)

                self.assertEqual(_recipients(queued), ["alice@example.org"] if expect_notice else [])
