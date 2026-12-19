
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pyotp
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from python_freeipa import exceptions

from core import views_settings
from core.forms_security import PasswordConfirmationMixin, make_otp_field
from core.forms_selfservice import OTPAddForm, PasswordChangeFreeIPAForm
from core.views_settings import OTP_KEY_LENGTH

COUNTRY_REQUIRED_MESSAGE = (
    "A valid country code is required before you can change settings. Please set it on the Profile tab."
)

FREEIPA_TEST_SETTINGS = {
    "FREEIPA_HOST": "ipa.test",
    "FREEIPA_VERIFY_SSL": False,
    "FREEIPA_SERVICE_USER": "svc",
    "FREEIPA_SERVICE_PASSWORD": "pw",
}


def _fake_freeipa_user(*, with_country: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        first_name="Alice",
        last_name="Test",
        full_name="Alice Test",
        email="alice@example.org",
        groups_list=[],
        _user_data={"fasstatusnote": ["US"]} if with_country else {},
    )


class _SettingsRequestMixin:
    def _add_session_and_messages(self, request: Any) -> Any:
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        setattr(request, "_messages", FallbackStorage(request))
        return request

    def _auth_user(self, username: str = "alice") -> Any:
        return SimpleNamespace(is_authenticated=True, get_username=lambda: username)

    def _post(self, data: dict[str, str]) -> Any:
        request = RequestFactory().post("/api/v1/settings/otp/", data=data)
        self._add_session_and_messages(request)
        request.user = self._auth_user()
        return request

    def _json(self, response: HttpResponse) -> dict[str, Any]:
        return json.loads(response.content)


class SettingsOTPViewTests(_SettingsRequestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self._agreements_enabled_patcher = patch(
            "core.views_settings.has_enabled_agreements",
            autospec=True,
            return_value=False,
        )
        self._agreements_enabled_patcher.start()
        self.addCleanup(self._agreements_enabled_patcher.stop)

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_reauthenticates_and_returns_secret_uri_and_qr(self):
        request = self._post({"add-description": "my phone", "add-password": "pw", "add-otp": "123456"})

        with (
            patch("core.views_settings._get_freeipa_client", autospec=True) as reauth_client,
            patch("core.views_settings.os.urandom", return_value=b"A" * OTP_KEY_LENGTH),
        ):
            response = views_settings.settings_otp_add_api(request)

        self.assertEqual(response.status_code, 200)
        payload = self._json(response)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["description"], "my phone")
        self.assertTrue(payload["secret"])
        self.assertTrue(payload["otp_uri"].startswith("otpauth://"))
        self.assertIn(payload["secret"], payload["otp_uri"])
        self.assertTrue(payload["otp_qr_png_b64"])
        # The current OTP is appended to the password, as FreeIPA expects for OTP-enabled accounts.
        reauth_client.assert_called_once_with("alice", "pw123456")

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_rejects_incorrect_password_as_field_error(self):
        request = self._post({"add-description": "my phone", "add-password": "wrong"})

        with patch(
            "core.views_settings._get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad password", 401),
        ):
            response = views_settings.settings_otp_add_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._json(response), {"ok": False, "errors": {"password": ["Incorrect password"]}})

    @override_settings(**FREEIPA_TEST_SETTINGS, AUTH_RATE_LIMIT_LOGIN_LIMIT=2)
    def test_otp_add_api_reauthentication_counts_against_the_password_guess_budget(self):
        with patch(
            "core.views_settings._get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad password", 401),
        ) as reauth_client:
            statuses = [
                views_settings.settings_otp_add_api(self._post({"add-description": "x", "add-password": "guess"})).status_code
                for _ in range(3)
            ]

        self.assertEqual(statuses, [400, 400, 429])
        self.assertEqual(reauth_client.call_count, 2)

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_reports_reauth_internal_error_as_form_error(self):
        request = self._post({"add-description": "my phone", "add-password": "pw"})

        with patch("core.views_settings._get_freeipa_client", autospec=True, side_effect=RuntimeError("ipa down")):
            response = views_settings.settings_otp_add_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self._json(response)["errors"],
            {"__all__": ["Unable to reauthenticate due to an internal error."]},
        )

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_requires_password(self):
        request = self._post({"add-description": "my phone"})

        with patch("core.views_settings._get_freeipa_client", autospec=True) as reauth_client:
            response = views_settings.settings_otp_add_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("password", self._json(response)["errors"])
        reauth_client.assert_not_called()

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_confirm_api_creates_token(self):
        secret = pyotp.random_base32()
        code = pyotp.TOTP(secret).now()
        request = self._post({"confirm-secret": secret, "confirm-description": "my phone", "confirm-code": code})

        with (
            patch("core.views_settings.FreeIPAUser.get", autospec=True, return_value=_fake_freeipa_user()),
            patch("core.views_settings._get_full_user", autospec=True, return_value=_fake_freeipa_user()),
            patch("core.views_settings.FreeIPAUser.get_client", autospec=True) as service_client,
        ):
            response = views_settings.settings_otp_confirm_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        service_client.return_value.otptoken_add.assert_called_once_with(
            o_ipatokenowner="alice",
            o_description="my phone",
            o_type="totp",
            o_ipatokenotpkey=secret,
        )

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_confirm_api_rejects_wrong_code_without_creating_token(self):
        secret = pyotp.random_base32()
        request = self._post({"confirm-secret": secret, "confirm-description": "my phone", "confirm-code": "000000"})

        with (
            patch("core.views_settings.FreeIPAUser.get", autospec=True, return_value=_fake_freeipa_user()),
            patch("core.views_settings._get_full_user", autospec=True, return_value=_fake_freeipa_user()),
            patch("core.views_settings.FreeIPAUser.get_client", autospec=True) as service_client,
        ):
            response = views_settings.settings_otp_confirm_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._json(response)["errors"], {"code": ["The code is wrong, please try again."]})
        service_client.return_value.otptoken_add.assert_not_called()

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_confirm_api_reports_freeipa_failure(self):
        secret = pyotp.random_base32()
        code = pyotp.TOTP(secret).now()
        request = self._post({"confirm-secret": secret, "confirm-description": "my phone", "confirm-code": code})

        with (
            patch("core.views_settings.FreeIPAUser.get", autospec=True, return_value=_fake_freeipa_user()),
            patch("core.views_settings._get_full_user", autospec=True, return_value=_fake_freeipa_user()),
            patch("core.views_settings.FreeIPAUser.get_client", autospec=True) as service_client,
        ):
            service_client.return_value.otptoken_add.side_effect = exceptions.FreeIPAError("boom", 500)
            response = views_settings.settings_otp_confirm_api(request)

        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._json(response), {"ok": False, "error": "Cannot create the token."})

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_confirm_api_requires_country_code(self):
        secret = pyotp.random_base32()
        code = pyotp.TOTP(secret).now()
        request = self._post({"confirm-secret": secret, "confirm-description": "my phone", "confirm-code": code})
        user_without_country = _fake_freeipa_user(with_country=False)

        with (
            patch("core.views_settings.FreeIPAUser.get", autospec=True, return_value=user_without_country),
            patch("core.views_settings._get_full_user", autospec=True, return_value=user_without_country),
            patch("core.views_settings.FreeIPAUser.get_client", autospec=True) as service_client,
        ):
            response = views_settings.settings_otp_confirm_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._json(response), {"ok": False, "error": COUNTRY_REQUIRED_MESSAGE})
        service_client.return_value.otptoken_add.assert_not_called()

    def test_otp_add_and_confirm_apis_reject_get(self):
        for view in (views_settings.settings_otp_add_api, views_settings.settings_otp_confirm_api):
            with self.subTest(view=view.__name__):
                request = RequestFactory().get("/api/v1/settings/otp/")
                request.user = self._auth_user()

                response = view(request)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(self._json(response), {"ok": False, "error": "Method not allowed."})


@override_settings(**FREEIPA_TEST_SETTINGS)
class SettingsOTPTokenActionApiTests(_SettingsRequestMixin, TestCase):
    """Rename/enable/disable/delete act on an existing token via the FreeIPA client."""

    def _call(
        self,
        view,
        data: dict[str, str],
        *,
        with_country: bool = True,
        mod_error: Exception | None = None,
        del_error: Exception | None = None,
    ):
        request = self._post(data)
        fake_user = _fake_freeipa_user(with_country=with_country)
        with (
            patch("core.views_settings.FreeIPAUser.get", autospec=True, return_value=fake_user),
            patch("core.views_settings._get_full_user", autospec=True, return_value=fake_user),
            patch("core.views_settings.FreeIPAUser.get_client", autospec=True) as get_client,
        ):
            self.client_mock = get_client.return_value
            self.client_mock.otptoken_find.return_value = {"result": [{"ipatokenuniqueid": ["t1"]}]}
            self.client_mock.otptoken_mod.side_effect = mod_error
            self.client_mock.otptoken_del.side_effect = del_error
            return view(request)

    def test_rename_updates_token_description(self):
        response = self._call(views_settings.settings_otp_rename_api, {"token": "t1", "description": "  laptop  "})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        self.client_mock.otptoken_mod.assert_called_once_with(a_ipatokenuniqueid="t1", o_description="laptop")

    def test_rename_without_modifications_is_success(self):
        response = self._call(
            views_settings.settings_otp_rename_api,
            {"token": "t1", "description": "laptop"},
            mod_error=exceptions.BadRequest("no modifications to be performed", 400),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})

    def test_rename_reports_freeipa_failure(self):
        response = self._call(
            views_settings.settings_otp_rename_api,
            {"token": "t1", "description": "laptop"},
            mod_error=exceptions.FreeIPAError("boom", 500),
        )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._json(response), {"ok": False, "error": "Cannot rename the token."})

    def test_enable_and_disable_toggle_token(self):
        for view, disabled in (
            (views_settings.settings_otp_enable_api, False),
            (views_settings.settings_otp_disable_api, True),
        ):
            with self.subTest(view=view.__name__):
                response = self._call(view, {"token": "t1"})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._json(response), {"ok": True})
                self.client_mock.otptoken_mod.assert_called_once_with(
                    a_ipatokenuniqueid="t1",
                    o_ipatokendisabled=disabled,
                )

    def test_enable_and_disable_report_freeipa_failure(self):
        for view, verb in (
            (views_settings.settings_otp_enable_api, "enable"),
            (views_settings.settings_otp_disable_api, "disable"),
        ):
            with self.subTest(view=view.__name__):
                response = self._call(
                    view,
                    {"token": "t1"},
                    mod_error=exceptions.FreeIPAError("ipa says no", 500),
                )

                self.assertEqual(response.status_code, 502)
                self.assertEqual(self._json(response), {"ok": False, "error": f"Cannot {verb} the token. ipa says no"})

    def test_delete_removes_token(self):
        response = self._call(views_settings.settings_otp_delete_api, {"token": "t1"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        self.client_mock.otptoken_del.assert_called_once_with(a_ipatokenuniqueid="t1")

    def test_delete_refuses_last_active_token(self):
        response = self._call(
            views_settings.settings_otp_delete_api,
            {"token": "t1"},
            del_error=exceptions.BadRequest("Can't delete last active token", 400),
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self._json(response),
            {"ok": False, "error": "Sorry, you cannot delete your last active token."},
        )

    def test_delete_reports_freeipa_failure(self):
        response = self._call(
            views_settings.settings_otp_delete_api,
            {"token": "t1"},
            del_error=exceptions.FreeIPAError("boom", 500),
        )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._json(response), {"ok": False, "error": "Cannot delete the token."})

    def test_token_actions_require_token(self):
        for view in (
            views_settings.settings_otp_rename_api,
            views_settings.settings_otp_enable_api,
            views_settings.settings_otp_disable_api,
            views_settings.settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                response = self._call(view, {"description": "laptop"})

                self.assertEqual(response.status_code, 400)
                payload = self._json(response)
                self.assertFalse(payload["ok"])
                self.assertIn("token", payload["errors"])
                self.client_mock.otptoken_mod.assert_not_called()
                self.client_mock.otptoken_del.assert_not_called()

    def test_token_actions_refuse_tokens_the_user_does_not_own(self):
        # The service account can change anyone's tokens, so the view itself must check ownership.
        for view in (
            views_settings.settings_otp_rename_api,
            views_settings.settings_otp_enable_api,
            views_settings.settings_otp_disable_api,
            views_settings.settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                response = self._call(view, {"token": "bobs-token", "description": "mine now"})

                self.assertEqual(response.status_code, 404)
                self.assertEqual(self._json(response), {"ok": False, "error": "Token not found."})
                self.client_mock.otptoken_find.assert_called_once_with(o_ipatokenowner="alice", o_all=True)
                self.client_mock.otptoken_mod.assert_not_called()
                self.client_mock.otptoken_del.assert_not_called()

    def test_token_actions_require_country_code(self):
        for view in (
            views_settings.settings_otp_rename_api,
            views_settings.settings_otp_enable_api,
            views_settings.settings_otp_disable_api,
            views_settings.settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                response = self._call(view, {"token": "t1", "description": "laptop"}, with_country=False)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(self._json(response), {"ok": False, "error": COUNTRY_REQUIRED_MESSAGE})
                self.client_mock.otptoken_mod.assert_not_called()
                self.client_mock.otptoken_del.assert_not_called()

    def test_token_actions_reject_get(self):
        for view in (
            views_settings.settings_otp_rename_api,
            views_settings.settings_otp_enable_api,
            views_settings.settings_otp_disable_api,
            views_settings.settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                request = RequestFactory().get("/api/v1/settings/otp/")
                request.user = self._auth_user()

                response = view(request)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(self._json(response), {"ok": False, "error": "Method not allowed."})


class SelfServiceOTPFormsConsolidationTests(TestCase):
    def test_password_change_form_uses_shared_confirmation_mixin(self) -> None:
        self.assertTrue(issubclass(PasswordChangeFreeIPAForm, PasswordConfirmationMixin))

    def test_selfservice_otp_fields_use_shared_otp_field_primitive(self) -> None:
        otp_add_form = OTPAddForm()
        expected_add_otp = make_otp_field(
            help_text="If your account already has OTP enabled, enter your current OTP.",
        )
        self.assertEqual(otp_add_form.fields["otp"].label, expected_add_otp.label)
        self.assertEqual(otp_add_form.fields["otp"].help_text, expected_add_otp.help_text)
        self.assertEqual(otp_add_form.fields["otp"].required, expected_add_otp.required)

        password_change_form = PasswordChangeFreeIPAForm()
        expected_change_otp = make_otp_field(
            help_text="If your account has OTP enabled, enter your current OTP.",
        )
        self.assertEqual(password_change_form.fields["otp"].label, expected_change_otp.label)
        self.assertEqual(password_change_form.fields["otp"].help_text, expected_change_otp.help_text)
        self.assertEqual(password_change_form.fields["otp"].required, expected_change_otp.required)
