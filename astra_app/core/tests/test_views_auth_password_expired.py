from unittest.mock import patch

import requests
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import TestCase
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

    def test_freeipa_error_logs_structured_extra(self) -> None:
        with (
            patch("core.views_auth.build_freeipa_client", autospec=True) as mocked_build,
            patch("core.views_auth.logger.warning", autospec=True) as mocked_warning,
        ):
            mocked_build.return_value.change_password.side_effect = exceptions.FreeIPAError("service down")
            response = self._post()

        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json()["errors"])
        mocked_warning.assert_called_once()
        log_kwargs = mocked_warning.call_args.kwargs
        self.assertEqual(log_kwargs["extra"]["event"], "astra.auth.password_expired.freeipa_error")
        self.assertEqual(log_kwargs["extra"]["component"], "auth")
        self.assertEqual(log_kwargs["extra"]["outcome"], "error")
        self.assertEqual(log_kwargs["extra"]["username"], "alice")
        self.assertEqual(log_kwargs["extra"]["error_type"], "FreeIPAError")
        self.assertEqual(log_kwargs["extra"]["error_message"], "service down")
        self.assertIn("service down", log_kwargs["extra"]["error_repr"])
        self.assertEqual(log_kwargs["extra"]["error_args"], "('service down',)")

    def test_rate_limit_denial_returns_429_and_skips_freeipa_call(self) -> None:
        with (
            # Only the password-guess budget is spent; the shared FreeIPA cost budget still has room.
            patch("core.auth_throttle.allow_request", side_effect=lambda **kw: kw["scope"] != "auth.login") as allow_mock,
            patch("core.views_auth.build_freeipa_client", autospec=True) as build_client_mock,
            patch("core.auth_throttle.logger.warning", autospec=True) as warning_mock,
        ):
            response = self._post(new="newpw12345", REMOTE_ADDR="198.51.100.41")

        self.assertEqual(response.status_code, 429)
        self.assertIn("Too many password change attempts", response.json()["errors"]["__all__"][0])
        build_client_mock.assert_not_called()
        self.assertEqual([call.kwargs["scope"] for call in allow_mock.call_args_list], ["freeipa.anonymous", "auth.login"])
        warning_mock.assert_called_once()

        allow_kwargs = allow_mock.call_args.kwargs
        self.assertEqual(allow_kwargs["scope"], "auth.login")
        self.assertEqual(allow_kwargs["key_parts"], ["198.51.100.41", "alice"])

        log_extra = warning_mock.call_args.kwargs["extra"]
        self.assertEqual(log_extra["event"], "astra.security.rate_limit.denied")
        self.assertEqual(log_extra["component"], "auth")
        self.assertEqual(log_extra["outcome"], "denied")
        self.assertEqual(log_extra["http_method"], "POST")
        self.assertIn("ip_hash", log_extra)
        self.assertIn("subject_hash", log_extra)
        self.assertNotIn("198.51.100.41", str(log_extra))
        self.assertNotIn("alice", str(log_extra).lower())

    def test_unexpected_error_logs_structured_extra(self) -> None:
        with (
            patch("core.views_auth.build_freeipa_client", autospec=True) as mocked_build,
            patch("core.views_auth.logger.exception", autospec=True) as mocked_exception,
        ):
            mocked_build.return_value.change_password.side_effect = RuntimeError("boom")
            response = self._post()

        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json()["errors"])
        mocked_exception.assert_called_once()
        log_kwargs = mocked_exception.call_args.kwargs
        self.assertEqual(log_kwargs["extra"]["event"], "astra.auth.password_expired.unexpected_error")
        self.assertEqual(log_kwargs["extra"]["component"], "auth")
        self.assertEqual(log_kwargs["extra"]["outcome"], "error")
        self.assertEqual(log_kwargs["extra"]["username"], "alice")
        self.assertEqual(log_kwargs["extra"]["error_type"], "RuntimeError")
        self.assertEqual(log_kwargs["extra"]["error_message"], "boom")
        self.assertIn("boom", log_kwargs["extra"]["error_repr"])
        self.assertEqual(log_kwargs["extra"]["error_args"], "('boom',)")
