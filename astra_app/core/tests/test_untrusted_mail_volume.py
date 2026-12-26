"""The site-wide count of mail that anonymous visitors and self-registered accounts can cause."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import (
    ensure_email_templates,
    login_as_freeipa,
    make_freeipa_user,
    no_such_group,
    no_such_user,
    patch_freeipa_users,
)

_ALERT = "astra.security.mail.untrusted_volume_high"


@override_settings(REGISTRATION_OPEN=True, DEFAULT_FROM_EMAIL="noreply@example.com")
class UntrustedMailVolumeTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_email_templates()

    def _register(self, username: str, email: str) -> int:
        ipa_client = SimpleNamespace(
            user_show=no_such_user, group_show=no_such_group, stageuser_add=Mock(return_value={"result": {}})
        )
        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            return self.client.post(
                reverse("api-register"),
                data={
                    "username": username,
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": email,
                    "over_16": "on",
                },
            ).status_code

    def _resend(self, username: str, email: str) -> int:
        ipa_client = SimpleNamespace(
            stageuser_show=lambda *args, **kwargs: {"result": {"uid": [username], "mail": [email]}}
        )
        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            return self.client.post(
                f'{reverse("api-register-confirm")}?username={username}', data={"username": username}
            ).status_code

    def _request_reset(self, identifier: str) -> int:
        user = make_freeipa_user("resetter", email="resetter@example.com")

        def _find(name: str) -> FreeIPAUser | None:
            return user if name == user.username else None

        # The email's context looks the user up again.
        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, side_effect=_find),
            patch_freeipa_users(user),
        ):
            return self.client.post(
                reverse("api-password-reset-request"), data={"username_or_email": identifier}
            ).status_code

    def _change_email(self, address: str) -> int:
        # Settings changes need a country.
        user = FreeIPAUser("changer", {"uid": ["changer"], "mail": ["old@example.org"], "fasstatusnote": ["US"]})
        login_as_freeipa(self.client, "changer")
        with patch_freeipa_users(user):
            status = self.client.post(
                reverse("api-settings-emails"), data={"mail": address, "fasRHBZEmail": ""}
            ).status_code
        self.client.logout()
        return status

    @override_settings(MAIL_UNTRUSTED_VOLUME_ALERT_THRESHOLD=3)
    def test_the_flows_share_one_count_that_alerts_once_and_never_refuses(self) -> None:
        with self.assertNoLogs("core.rate_limit", level="WARNING"):
            self.assertEqual(self._register("signup-one", "one@example.com"), 200)
            self.assertEqual(self._resend("signup-one", "one@example.com"), 200)

        with self.assertLogs("core.rate_limit", level="WARNING") as logs:
            self.assertEqual(self._change_email("new@example.org"), 200)
        self.assertEqual([(record.event, record.levelname) for record in logs.records], [(_ALERT, "ERROR")])

        with self.assertNoLogs("core.rate_limit", level="WARNING"):
            self.assertEqual(self._request_reset("resetter"), 200)

    @override_settings(MAIL_UNTRUSTED_VOLUME_ALERT_THRESHOLD=2, AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=1)
    def test_mail_that_is_not_queued_is_not_counted(self) -> None:
        with self.assertNoLogs("core.rate_limit", level="WARNING"):
            self.assertEqual(self._register("signup-one", "one@example.com"), 200)
            # The inbox has had its mail: a signup is refused and a resend is skipped.
            self.assertEqual(self._register("signup-two", "one@example.com"), 429)
            self.assertEqual(self._resend("signup-one", "one@example.com"), 200)
            self.assertEqual(self._request_reset("nobody"), 200)

        with self.assertLogs("core.rate_limit", level="WARNING") as logs:
            self.assertEqual(self._request_reset("resetter"), 200)
        self.assertEqual([record.event for record in logs.records], [_ALERT])
