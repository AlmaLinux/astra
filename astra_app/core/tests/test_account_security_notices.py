import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pyotp
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from post_office.models import EmailTemplate
from python_freeipa import exceptions

from core import views_settings
from core.freeipa.user import FreeIPAUser
from core.models import IPAUser
from core.templated_email import configured_email_template_names
from core.tests.test_views_selfservice_otp import FREEIPA_TEST_SETTINGS, _fake_freeipa_user, _SettingsRequestMixin
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users
from core.tokens import make_settings_email_validation_token


def _alice(mail: str = "alice@example.org") -> FreeIPAUser:
    return FreeIPAUser(
        "alice",
        {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "mail": [mail], "fasstatusnote": ["US"]},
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
        patcher = patch("core.views_settings.has_enabled_agreements", autospec=True, return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _keys_request(self, ssh: str) -> object:
        return self._post({"fasGPGKeyId": "", "ipasshpubkey": ssh})

    def test_saved_key_change_notifies_the_current_primary_address(self) -> None:
        fu = _fake_freeipa_user()
        fu._user_data = {"fasstatusnote": ["US"], "ipasshpubkey": []}

        with (
            _captured_notices() as queued,
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings._update_user_attrs", autospec=True, return_value=([], True)),
        ):
            response = views_settings.settings_keys_api(self._keys_request("ssh-ed25519 AAAA alice@example"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_recipients(queued), ["alice@example.org"])
        call = queued.call_args.kwargs
        self.assertEqual(call["template_name"], settings.ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME)
        self.assertIn("SSH or GPG keys", call["context"]["change"])

    def test_unchanged_or_failed_key_save_sends_no_notice(self) -> None:
        fu = _fake_freeipa_user()
        fu._user_data = {"fasstatusnote": ["US"], "ipasshpubkey": ["ssh-ed25519 AAAA alice@example"]}
        for name, update in (
            ("unchanged", patch("core.views_settings._update_user_attrs", autospec=True, return_value=([], False))),
            ("failed", patch("core.views_settings._update_user_attrs", autospec=True, side_effect=RuntimeError("boom"))),
        ):
            with self.subTest(name), _captured_notices() as queued, update, patch(
                "core.views_settings._get_full_user", autospec=True, return_value=fu
            ):
                views_settings.settings_keys_api(self._keys_request("ssh-ed25519 BBBB other@example"))

            queued.assert_not_called()

    def test_a_failing_notice_does_not_fail_the_saved_change(self) -> None:
        fu = _fake_freeipa_user()
        fu._user_data = {"fasstatusnote": ["US"], "ipasshpubkey": []}

        with (
            _captured_notices() as queued,
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings._update_user_attrs", autospec=True, return_value=([], True)),
        ):
            queued.side_effect = EmailTemplate.DoesNotExist("gone")
            response = views_settings.settings_keys_api(self._keys_request("ssh-ed25519 AAAA alice@example"))

        self.assertEqual(response.status_code, 200)

    def test_password_change_notifies_only_when_it_succeeds(self) -> None:
        data = {"current_password": "old", "new_password": "Newpassw0rd!x", "confirm_new_password": "Newpassw0rd!x"}
        fu = _fake_freeipa_user()
        for error, expect_notice in ((None, True), (exceptions.PWChangeInvalidPassword("bad", 400), False)):
            with self.subTest(error=error):
                with (
                    _captured_notices() as queued,
                    patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
                    patch("core.views_settings._build_freeipa_client", autospec=True) as build,
                ):
                    build.return_value.change_password.side_effect = error
                    views_settings.settings_password_api(self._post(data))

                self.assertEqual(_recipients(queued), ["alice@example.org"] if expect_notice else [])

    def test_otp_token_changes_notify_the_owner(self) -> None:
        secret = pyotp.random_base32()
        request = self._post({"confirm-code": pyotp.TOTP(secret).now()})
        request.session["_otp_pending"] = {"secret": secret, "description": "", "issued_at": time.time()}
        fu = _fake_freeipa_user()
        with (
            _captured_notices() as queued,
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings.FreeIPAUser.get_client", autospec=True),
            override_settings(OTP_ENROLMENT_MAX_AGE_SECONDS=600),
        ):
            response = views_settings.settings_otp_confirm_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_recipients(queued), ["alice@example.org"])
        self.assertIn("OTP token was added", queued.call_args.kwargs["context"]["change"])

        for view in (
            views_settings.settings_otp_enable_api,
            views_settings.settings_otp_disable_api,
            views_settings.settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                with (
                    _captured_notices() as queued,
                    patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
                    patch("core.views_settings.FreeIPAUser.get_client", autospec=True) as get_client,
                    patch(
                        "core.views_settings.FreeIPAUser.otp_tokens",
                        autospec=True,
                        return_value=[{"ipatokenuniqueid": ["t1"]}, {"ipatokenuniqueid": ["t2"]}],
                    ),
                    patch("core.views_settings._get_freeipa_client", autospec=True),
                ):
                    response = view(self._post({"token": "t1", "password": "pw"}))

                self.assertEqual(response.status_code, 200, get_client.mock_calls)
                self.assertEqual(_recipients(queued), ["alice@example.org"])

    def test_failed_otp_token_action_sends_no_notice(self) -> None:
        fu = _fake_freeipa_user()
        with (
            _captured_notices() as queued,
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings.FreeIPAUser.otp_tokens", autospec=True, return_value=[{"ipatokenuniqueid": ["t1"]}]),
            patch("core.views_settings._get_freeipa_client", autospec=True, side_effect=exceptions.Unauthorized("no", 401)),
        ):
            response = views_settings.settings_otp_delete_api(self._post({"token": "t1", "password": "wrong"}))

        self.assertEqual(response.status_code, 400)
        queued.assert_not_called()


@override_settings(**FREEIPA_TEST_SETTINGS, SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
class EmailChangeNoticeTests(_SettingsRequestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        patcher = patch("core.views_settings.has_enabled_agreements", autospec=True, return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _validate(self, attr: str, value: str, *, old_mail: str = "old@example.org") -> tuple[int, MagicMock]:
        token = make_settings_email_validation_token({"u": "alice", "a": attr, "v": value})
        request = self._post({"token": token})
        fu = _fake_freeipa_user()
        fu.email = old_mail
        with (
            # FreeIPA's cache may still answer with the old address right after the update.
            _captured_notices(old_mail) as queued,
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings._update_user_attrs", autospec=True, return_value=([], True)),
        ):
            response = views_settings.settings_email_validate_api(request)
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
        fu = _fake_freeipa_user()
        fu._user_data = {"mail": ["old@example.org"], "fasRHBZEmail": ["bz@example.org"], "fasstatusnote": ["US"]}
        request = self._post({"mail": "bz@example.org", "fasRHBZEmail": "bz@example.org"})

        with (
            _captured_notices("old@example.org") as queued,
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings._update_user_attrs", autospec=True, return_value=([], True)),
        ):
            response = views_settings.settings_emails_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_recipients(queued), ["bz@example.org", "old@example.org"])

    def test_requesting_an_email_change_sends_no_notice_until_it_is_applied(self) -> None:
        fu = _fake_freeipa_user()
        fu._user_data = {"mail": ["old@example.org"], "fasRHBZEmail": [""], "fasstatusnote": ["US"]}
        request = self._post({"mail": "new@example.org", "fasRHBZEmail": ""})

        with (
            _captured_notices("old@example.org") as queued,
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings._send_email_validation_email", autospec=True),
        ):
            response = views_settings.settings_emails_api(request)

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
                "core.freeipa.user._with_freeipa_service_client_retry",
                side_effect=lambda _get, fn: fn(MagicMock(otptoken_find=MagicMock(return_value={"result": []}))),
            ),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=None),
            patch("core.admin.FreeIPAGroup.all", return_value=[SimpleNamespace(cn="admins")]),
        ):
            self.client.post(
                reverse("admin:auth_ipauser_change", args=["alex"]),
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
