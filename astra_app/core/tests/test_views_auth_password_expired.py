from unittest.mock import patch

import requests
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from python_freeipa import exceptions

from core.freeipa.utils import _user_cache_key
from core.tests.utils_test_data import make_freeipa_user, patch_freeipa_users


class PasswordExpiredViewTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        # These tests are about the view, not about FreeIPA's minimum password length.
        min_length_patcher = patch("core.forms_security.password_min_length", autospec=True, return_value=None)
        min_length_patcher.start()
        self.addCleanup(min_length_patcher.stop)

    def _post(self, *, username: str = "alice", current: str = "oldpw", new: str = "newpw", **extra: str):
        return self.client.post(
            reverse("api-password-expired"),
            {"username": username, "current_password": current, "new_password": new, "confirm_new_password": new},
            **extra,
        )

    def test_page_is_a_data_free_vue_shell(self) -> None:
        response = self.client.get(reverse("password-expired"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-auth-recovery-password-expired-root=""')
        self.assertContains(response, f'data-auth-recovery-password-expired-api-url="{reverse("api-password-expired")}"')
        self.assertContains(response, f'data-auth-recovery-password-expired-login-url="{reverse("login")}"')
        self.assertNotContains(response, 'id="auth-recovery-initial-payload"')
        self.assertNotContains(response, 'id="id_username"')

    def test_get_api_returns_form_prefilled_from_session(self) -> None:
        session = self.client.session
        session["_freeipa_pwexp_username"] = "alice"
        session.save()

        response = self.client.get(reverse("api-password-expired"))

        self.assertEqual(response.status_code, 200)
        form = response.json()["form"]
        self.assertFalse(form["is_bound"])
        self.assertEqual(form["fields"][0]["name"], "username")
        self.assertEqual(form["fields"][0]["value"], "alice")

    def test_success_clears_session_username_and_flashes(self) -> None:
        session = self.client.session
        session["_freeipa_pwexp_username"] = "alice"
        session.save()
        cache.set(_user_cache_key("alice"), {"uid": ["alice"], "krbLastPwdChange": ["20260101000000Z"]})

        with (
            patch("core.views_auth.build_freeipa_client", autospec=True) as mocked_build,
            patch("core.views_auth.send_account_security_notice", autospec=True) as notice,
            # The device cookie is set from a fresh lookup.
            patch_freeipa_users(make_freeipa_user("alice")),
        ):
            mocked_build.return_value.change_password.return_value = None
            response = self._post()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        notice.assert_called_once_with(username="alice", change="Your password was changed.")
        self.assertIsNone(self.client.session.get("_freeipa_pwexp_username"))
        self.assertIsNone(cache.get(_user_cache_key("alice")))

        msgs = [m.message for m in get_messages(response.wsgi_request)]
        self.assertIn("Password changed. Please log in.", msgs)

    def test_weak_new_passwords_are_rejected_before_calling_freeipa(self) -> None:
        for weak in ("password", "12345678", "alice123"):
            with self.subTest(password=weak):
                with patch("core.views_auth.build_freeipa_client", autospec=True) as mocked_build:
                    response = self._post(new=weak)

                self.assertEqual(response.status_code, 400)
                self.assertIn("new_password", response.json()["errors"])
                mocked_build.return_value.change_password.assert_not_called()

    def test_policy_error_shows_form_error(self) -> None:
        with patch("core.views_auth.build_freeipa_client", autospec=True) as mocked_build:
            mocked_build.return_value.change_password.side_effect = exceptions.PWChangePolicyError("policy")
            response = self._post(new="weak")

        self.assertEqual(response.status_code, 400)
        self.assertIn("Password change rejected by policy", str(response.json()["errors"]))

    def test_refusals_and_outages_report_failure_and_announce_no_change(self) -> None:
        failures = {
            "not authorised": (exceptions.Unauthorized("no"), "check your username"),
            "still expired": (exceptions.PasswordExpired("expired"), "Password is expired"),
            "FreeIPA down": (requests.exceptions.ConnectionError("down"), "temporarily unavailable"),
        }
        session = self.client.session
        session["_freeipa_pwexp_username"] = "alice"
        session.save()
        for label, (error, message) in failures.items():
            with self.subTest(failure=label):
                with (
                    patch("core.views_auth.build_freeipa_client", autospec=True) as mocked_build,
                    patch("core.views_auth.send_account_security_notice", autospec=True) as notice,
                ):
                    mocked_build.return_value.change_password.side_effect = error
                    response = self._post()

                self.assertEqual(response.status_code, 400)
                self.assertIn(message, " ".join(response.json()["errors"]["__all__"]))
                notice.assert_not_called()
                self.assertEqual(self.client.session.get("_freeipa_pwexp_username"), "alice")

    def test_invalid_current_password_marks_field_error(self) -> None:
        with patch("core.views_auth.build_freeipa_client", autospec=True) as mocked_build:
            mocked_build.return_value.change_password.side_effect = exceptions.PWChangeInvalidPassword("bad")
            response = self._post(current="wrongpw")

        self.assertEqual(response.status_code, 400)
        self.assertIn("current_password", response.json()["errors"])

    def test_a_failure_of_freeipa_is_a_form_error(self) -> None:
        for error in (exceptions.FreeIPAError("service down"), RuntimeError("boom")):
            with (
                self.subTest(error=error),
                patch("core.views_auth.build_freeipa_client", autospec=True) as mocked_build,
            ):
                mocked_build.return_value.change_password.side_effect = error
                response = self._post()

                self.assertEqual(response.status_code, 400)
                self.assertIn("__all__", response.json()["errors"])

    @override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=1)
    def test_rate_limit_denial_returns_429_and_skips_freeipa_call(self) -> None:
        with (
            patch("core.views_auth.build_freeipa_client", autospec=True) as build_client_mock,
            patch("core.views_auth.send_account_security_notice", autospec=True),
            patch("core.views_auth.FreeIPAUser.get", autospec=True, return_value=None),
        ):
            first, response = (self._post(new="newpw12345") for _ in range(2))

        self.assertEqual((first.status_code, response.status_code), (200, 429))
        self.assertIn("Too many password change attempts", response.json()["errors"]["__all__"][0])
        build_client_mock.assert_called_once()
