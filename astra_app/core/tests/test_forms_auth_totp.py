
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.test import RequestFactory, TestCase

from core.forms_auth import FreeIPAAuthenticationForm


class FreeIPAAuthenticationFormTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def test_appends_otp_to_password(self):
        request = RequestFactory().post("/login/")

        user = SimpleNamespace(is_active=True)
        otp_lookup_client = SimpleNamespace(
            otptoken_find=Mock(return_value={"result": [{"ipatokenuniqueid": ["token-1"]}]})
        )

        with (
            patch("core.forms_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
            patch("django.contrib.auth.forms.authenticate", autospec=True) as authenticate,
        ):
            authenticate.return_value = user
            form = FreeIPAAuthenticationForm(
                request=request,
                data={
                    "username": "alice",
                    "password": "pw",
                    "otp": "123456",
                },
            )
            self.assertTrue(form.is_valid())

            authenticate.assert_called_with(request, username="alice", password="pw123456")

    def test_email_identifier_resolves_to_username_before_auth(self) -> None:
        request = RequestFactory().post("/login/")
        user = SimpleNamespace(is_active=True)

        with (
            patch("core.forms_auth.FreeIPAUser.find_by_email", autospec=True) as find_by_email,
            patch("core.forms_auth.FreeIPAUser.get", side_effect=AssertionError("login form should not do a second caller-local lookup")),
            patch("django.contrib.auth.forms.authenticate", autospec=True) as authenticate,
        ):
            find_by_email.return_value = SimpleNamespace(username="alice")
            authenticate.return_value = user

            form = FreeIPAAuthenticationForm(
                request=request,
                data={
                    "username": "alice@example.com",
                    "password": "pw",
                    "otp": "",
                },
            )

            self.assertTrue(form.is_valid())
            self.assertEqual(find_by_email.call_count, 1)
            self.assertEqual(find_by_email.call_args.args[-1], "alice@example.com")
            authenticate.assert_called_once_with(request, username="alice", password="pw")

    def test_otp_retry_does_not_fallback_when_otp_tokens_exist(self) -> None:
        request = RequestFactory().post("/login/")

        otp_lookup_client = SimpleNamespace(
            otptoken_find=Mock(return_value={"result": [{"ipatokenuniqueid": ["token-1"]}]})
        )

        with (
            patch("core.forms_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
            patch("django.contrib.auth.forms.authenticate", autospec=True) as authenticate,
        ):
            authenticate.return_value = None

            form = FreeIPAAuthenticationForm(
                request=request,
                data={
                    "username": "alice",
                    "password": "pw",
                    "otp": "123456",
                },
            )

            self.assertFalse(form.is_valid())
            self.assertEqual(authenticate.call_count, 1)

    def test_otp_is_appended_when_otp_lookup_errors(self) -> None:
        request = RequestFactory().post("/login/")

        with (
            patch(
                "core.forms_auth.FreeIPAUser.get_client",
                autospec=True,
                side_effect=RuntimeError("otp lookup failed"),
            ),
            patch("django.contrib.auth.forms.authenticate", autospec=True) as authenticate,
        ):
            authenticate.return_value = None

            form = FreeIPAAuthenticationForm(
                request=request,
                data={
                    "username": "alice",
                    "password": "pw",
                    "otp": "123456",
                },
            )

            self.assertFalse(form.is_valid())
            authenticate.assert_called_once_with(request, username="alice", password="pw123456")
