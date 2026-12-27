
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pyotp
import requests
from django.core.cache import cache
from django.db import DEFAULT_DB_ALIAS, connection, connections
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from python_freeipa import exceptions

from core.auth_throttle import release_password_guess_reservations
from core.forms_security import make_otp_field
from core.forms_selfservice import OTPAddForm, PasswordChangeFreeIPAForm
from core.rate_limit import clear_rate_limit
from core.tests.utils_test_data import request_with_session
from core.views_settings.otp import (
    OTP_KEY_LENGTH,
    settings_otp_add_api,
    settings_otp_confirm_api,
    settings_otp_delete_api,
    settings_otp_disable_api,
    settings_otp_enable_api,
    settings_otp_rename_api,
)

COUNTRY_REQUIRED_MESSAGE = (
    "A valid country code is required before you can change settings. Please set it on the Profile tab."
)

WRONG_CODE_MESSAGE = "That code is wrong or has expired. Enter the current one."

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
    def _auth_user(self, username: str = "alice") -> Any:
        return SimpleNamespace(is_authenticated=True, get_username=lambda: username, email=f"{username}@example.org")

    def _post(self, data: dict[str, str], *, session_of: Any = None) -> Any:
        request = RequestFactory().post("/api/v1/settings/otp/", data=data)
        request_with_session(request)
        if session_of is not None:
            # A later request of the same browser session.
            request.session = session_of.session
        request.user = self._auth_user()
        return request

    def _json(self, response: HttpResponse) -> dict[str, Any]:
        return json.loads(response.content)


class SettingsOTPViewTests(_SettingsRequestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self._agreements_enabled_patcher = patch(
            "core.views_settings.shell.has_enabled_agreements",
            autospec=True,
            return_value=False,
        )
        self._agreements_enabled_patcher.start()
        self.addCleanup(self._agreements_enabled_patcher.stop)

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_reauthenticates_and_returns_secret_uri_and_qr(self):
        request = self._post({"add-description": "my phone", "add-password": "pw", "add-otp": "123456"})

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth_client,
            patch("core.views_settings.otp.os.urandom", return_value=b"A" * OTP_KEY_LENGTH),
        ):
            response = settings_otp_add_api(request)

        self.assertEqual(response.status_code, 200)
        payload = self._json(response)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["otp_uri"].startswith("otpauth://"))
        self.assertNotIn("secret", payload)
        self.assertTrue(payload["otp_qr_png_b64"])
        # The current OTP is appended to the password, as FreeIPA expects for OTP-enabled accounts.
        reauth_client.assert_called_once_with("alice", "pw123456", first_host=None)

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_rejects_incorrect_password_as_field_error(self):
        request = self._post({"add-description": "my phone", "add-password": "wrong"})

        with patch(
            "core.views_settings._helpers.get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad password", 401),
        ):
            response = settings_otp_add_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._json(response), {"ok": False, "errors": {"password": ["Unable to verify your current password."]}})

    @override_settings(**FREEIPA_TEST_SETTINGS, AUTH_RATE_LIMIT_LOGIN_LIMIT=2)
    def test_otp_add_api_reauthentication_counts_against_the_password_guess_budget(self):
        with patch(
            "core.views_settings._helpers.get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad password", 401),
        ) as reauth_client:
            statuses = [
                settings_otp_add_api(self._post({"add-description": "x", "add-password": "guess"})).status_code
                for _ in range(3)
            ]

        self.assertEqual(statuses, [400, 400, 429])
        self.assertEqual(reauth_client.call_count, 2)

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_reports_a_reauth_outage_as_a_form_error_not_a_wrong_password(self):
        request = self._post({"add-description": "my phone", "add-password": "pw"})

        with (
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True, side_effect=RuntimeError("ipa down")),
            self.assertLogs("core.views_settings", "ERROR"),
        ):
            response = settings_otp_add_api(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self._json(response)["errors"],
            {"__all__": ["Unable to verify your current password right now. Please try again later."]},
        )

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_requires_password(self):
        request = self._post({"add-description": "my phone"})

        with patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth_client:
            response = settings_otp_add_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("password", self._json(response)["errors"])
        reauth_client.assert_not_called()

    def _enrol(self, description: str = "my phone") -> tuple[Any, str]:
        """Run the add step; return its request (for its session) and the secret the server issued."""
        add_request = self._post({"add-description": description, "add-password": "pw"})
        with patch("core.views_settings._helpers.get_freeipa_client", autospec=True):
            response = settings_otp_add_api(add_request)
        return add_request, pyotp.parse_uri(self._json(response)["otp_uri"]).secret

    def _confirm(
        self,
        add_request: Any,
        data: dict[str, str],
        *,
        user: SimpleNamespace | None = None,
        add_error: Exception | None = None,
    ) -> tuple[HttpResponse, Any]:
        """Post the confirm step in the add step's session; return the response and the service client mock."""
        request = self._post(data, session_of=add_request)
        fake_user = user or _fake_freeipa_user()
        with (
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True) as service_client,
        ):
            service_client.return_value.otptoken_add.side_effect = add_error
            response = settings_otp_confirm_api(request)
        return response, service_client.return_value

    @override_settings(**FREEIPA_TEST_SETTINGS)
    def test_otp_add_api_rejects_a_token_name_too_long_for_a_qr_code_on_the_field(self):
        max_length = OTPAddForm.base_fields["description"].max_length
        self.assertIsNotNone(max_length)
        for length in (max_length + 1, 3000):
            with self.subTest(length=length):
                request = self._post({"add-description": "x" * length, "add-password": "pw"})
                with patch("core.views_settings._helpers.get_freeipa_client", autospec=True) as reauth_client:
                    response = settings_otp_add_api(request)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(self._json(response)["errors"]), ["description"])
                reauth_client.assert_not_called()

    def test_otp_add_api_fits_the_longest_token_name_and_issuer_in_a_qr_code(self):
        # An emoji is 12 characters once percent-encoded, and the username is in the link twice.
        username = "u" * 255
        name = "\U0001f511" * OTPAddForm.base_fields["description"].max_length
        request = self._post({"add-description": name, "add-password": "pw"})
        request.user = self._auth_user(username)

        with (
            override_settings(**FREEIPA_TEST_SETTINGS | {"FREEIPA_HOST": f"ipa.{'a' * 60}.org"}),
            patch("core.views_settings._helpers.get_freeipa_client", autospec=True),
        ):
            response = settings_otp_add_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self._json(response)["otp_qr_png_b64"])

    @override_settings(**FREEIPA_TEST_SETTINGS, OTP_ENROLMENT_MAX_AGE_SECONDS=600)
    def test_otp_confirm_api_creates_token_from_the_server_issued_secret(self):
        add_request, secret = self._enrol("my phone")

        response, client = self._confirm(add_request, {"confirm-code": pyotp.TOTP(secret).now()})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        client.otptoken_add.assert_called_once_with(
            o_ipatokenowner="alice",
            o_description="my phone",
            o_type="totp",
            o_ipatokenotpkey=secret,
        )

    @override_settings(**FREEIPA_TEST_SETTINGS, OTP_ENROLMENT_MAX_AGE_SECONDS=600)
    def test_otp_confirm_api_without_a_prior_add_is_rejected(self):
        # A session holder without the password must not enrol a secret of their own choosing.
        secret = pyotp.random_base32()
        request = self._post({"confirm-secret": secret, "confirm-code": pyotp.TOTP(secret).now()})
        with (
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=_fake_freeipa_user()),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True) as service_client,
        ):
            response = settings_otp_confirm_api(request)

        self.assertEqual(response.status_code, 400)
        service_client.return_value.otptoken_add.assert_not_called()

    @override_settings(**FREEIPA_TEST_SETTINGS, OTP_ENROLMENT_MAX_AGE_SECONDS=600)
    def test_otp_confirm_api_ignores_a_client_chosen_secret_and_description(self):
        add_request, secret = self._enrol("my phone")
        own_secret = pyotp.random_base32()

        response, client = self._confirm(
            add_request,
            {"confirm-secret": own_secret, "confirm-description": "evil", "confirm-code": pyotp.TOTP(own_secret).now()},
        )

        self.assertEqual(response.status_code, 400)
        client.otptoken_add.assert_not_called()

        response, client = self._confirm(
            add_request,
            {"confirm-secret": own_secret, "confirm-description": "evil", "confirm-code": pyotp.TOTP(secret).now()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(client.otptoken_add.call_args.kwargs["o_ipatokenotpkey"], secret)
        self.assertEqual(client.otptoken_add.call_args.kwargs["o_description"], "my phone")

    @override_settings(**FREEIPA_TEST_SETTINGS, OTP_ENROLMENT_MAX_AGE_SECONDS=600)
    def test_otp_confirm_api_cannot_be_replayed(self):
        add_request, secret = self._enrol()
        data = {"confirm-code": pyotp.TOTP(secret).now()}
        self.assertEqual(self._confirm(add_request, data)[0].status_code, 200)

        response, client = self._confirm(add_request, data)

        self.assertEqual(response.status_code, 400)
        client.otptoken_add.assert_not_called()

    @override_settings(**FREEIPA_TEST_SETTINGS, OTP_ENROLMENT_MAX_AGE_SECONDS=600)
    def test_otp_confirm_api_rejects_an_expired_pending_secret(self):
        add_request, secret = self._enrol()

        with patch("core.views_settings.otp.time.time", return_value=time.time() + 601):
            response, client = self._confirm(add_request, {"confirm-code": pyotp.TOTP(secret).now()})

        self.assertEqual(response.status_code, 400)
        client.otptoken_add.assert_not_called()

    @override_settings(**FREEIPA_TEST_SETTINGS, OTP_ENROLMENT_MAX_AGE_SECONDS=600)
    def test_otp_confirm_api_rejects_wrong_code_without_creating_token(self):
        add_request, _secret = self._enrol()

        response, client = self._confirm(add_request, {"confirm-code": "000000"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self._json(response)["errors"], {"code": ["That code is wrong or has expired. Enter the current one."]}
        )
        client.otptoken_add.assert_not_called()

    @override_settings(**FREEIPA_TEST_SETTINGS, OTP_ENROLMENT_MAX_AGE_SECONDS=600)
    def test_otp_confirm_api_reports_freeipa_failure(self):
        add_request, secret = self._enrol()

        with self.assertLogs("core.views_settings", "ERROR"):
            response, _client = self._confirm(
                add_request,
                {"confirm-code": pyotp.TOTP(secret).now()},
                add_error=exceptions.FreeIPAError("boom", 500),
            )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._json(response), {"ok": False, "error": "Cannot create the token."})

    @override_settings(**FREEIPA_TEST_SETTINGS, OTP_ENROLMENT_MAX_AGE_SECONDS=600)
    def test_otp_confirm_api_requires_country_code(self):
        add_request, secret = self._enrol()

        response, client = self._confirm(
            add_request,
            {"confirm-code": pyotp.TOTP(secret).now()},
            user=_fake_freeipa_user(with_country=False),
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._json(response), {"ok": False, "error": COUNTRY_REQUIRED_MESSAGE})
        client.otptoken_add.assert_not_called()

    def test_otp_add_and_confirm_apis_reject_get(self):
        for view in (settings_otp_add_api, settings_otp_confirm_api):
            with self.subTest(view=view.__name__):
                request = RequestFactory().get("/api/v1/settings/otp/")
                request.user = self._auth_user()

                response = view(request)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(self._json(response), {"ok": False, "error": "Method not allowed."})


@override_settings(**FREEIPA_TEST_SETTINGS)
class SettingsOTPTokenActionApiTests(_SettingsRequestMixin, TestCase):
    """Rename/enable/disable/delete act on an existing token via the FreeIPA client."""

    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def _call(
        self,
        view,
        data: dict[str, str],
        *,
        with_country: bool = True,
        mod_error: Exception | None = None,
        del_error: Exception | None = None,
        password: str | None = "pw",
        reauth_error: Exception | None = None,
        tokens: tuple[tuple[Any, ...], ...] = (("t1", False),),
        check_logins: bool = False,
    ):
        """`tokens` is the user's tokens as (id, disabled[, other attributes]).

        `check_logins` runs the real `get_freeipa_client`, for a test that fakes the login itself.
        """
        request = self.request = self._post(data if password is None else {"password": password, **data})
        self.session_key = request.session.session_key
        fake_user = _fake_freeipa_user(with_country=with_country)
        with (
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=fake_user),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True) as get_client,
            nullcontext()
            if check_logins
            else patch(
                "core.views_settings._helpers.get_freeipa_client", autospec=True, side_effect=reauth_error
            ) as reauth_client,
            patch("core.views_settings.otp.send_account_security_notice", autospec=True) as notice,
        ):
            self.notice = notice
            self.reauth_client = reauth_client
            self.client_mock = get_client.return_value
            self.client_mock.otptoken_find.return_value = {
                "result": [
                    {"ipatokenuniqueid": [token_id], "ipatokendisabled": [disabled], **(extra[0] if extra else {})}
                    for token_id, disabled, *extra in tokens
                ]
            }
            self.client_mock.current_host = "ipa2.test"
            self.client_mock.otptoken_mod.side_effect = mod_error
            self.client_mock.otptoken_del.side_effect = del_error
            return view(request)

    def _reenable(self, data: dict[str, str] | None = None, **kwargs: Any) -> HttpResponse:
        """Enable the only token while it is disabled, which turns two-factor on again."""
        data = {"otp": "123456"} if data is None else data
        kwargs.setdefault("tokens", (("t1", True),))
        return self._call(settings_otp_enable_api, {"token": "t1", **data}, **kwargs)

    def _assert_token_writes(self, *disabled: bool) -> None:
        self.assertEqual(
            [call.kwargs for call in self.client_mock.otptoken_mod.call_args_list],
            [{"a_ipatokenuniqueid": "t1", "o_ipatokendisabled": value} for value in disabled],
        )

    def _assert_nothing_else_changed(self) -> None:
        self.notice.assert_not_called()
        self.assertEqual(self.request.session.session_key, self.session_key)

    def test_reenabling_two_factor_keeps_the_token_once_its_code_logs_in(self):
        response = self._reenable()

        self.assertEqual(response.status_code, 200)
        # The password alone first, so that a wrong one has its own error.
        self.assertEqual(
            [call.args for call in self.reauth_client.call_args_list], [("alice", "pw"), ("alice", "pw123456")]
        )
        self._assert_token_writes(False)
        self.notice.assert_called_once()
        self.assertNotEqual(self.request.session.session_key, self.session_key)

    def test_reenabling_two_factor_with_a_wrong_code_disables_the_token_again(self):
        response = self._reenable(reauth_error=[None, exceptions.InvalidSessionPassword("bad", 401)])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._json(response)["errors"], {"otp": [WRONG_CODE_MESSAGE]})
        self._assert_token_writes(False, True)
        self._assert_nothing_else_changed()

    def test_reenabling_two_factor_without_a_code_writes_nothing(self):
        # The server decides a code is needed, whatever the page sent.
        for data in ({}, {"otp": "  "}):
            with self.subTest(data=data):
                response = self._reenable(data)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(self._json(response)["errors"], {"otp": [WRONG_CODE_MESSAGE]})
                self.client_mock.otptoken_mod.assert_not_called()
                self.reauth_client.assert_not_called()
                self._assert_nothing_else_changed()

    def test_reenabling_two_factor_with_a_wrong_password_writes_nothing(self):
        response = self._reenable(reauth_error=exceptions.InvalidSessionPassword("bad", 401))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(self._json(response)["errors"]), ["password"])
        self.client_mock.otptoken_mod.assert_not_called()

    def test_an_outage_while_checking_the_code_is_not_reported_as_a_wrong_code(self):
        with self.assertLogs("core", level="INFO") as logs:
            response = self._reenable(
                {"otp": "918273"},
                password="S3cret-pass",
                reauth_error=[None, requests.exceptions.ConnectionError("down")],
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self._json(response)["errors"],
            {"__all__": ["Unable to verify your current password right now. Please try again later."]},
        )
        self._assert_token_writes(False, True)
        self._assert_nothing_else_changed()
        for secret in ("918273", "S3cret-pass"):
            self.assertNotIn(secret, "\n".join(logs.output))

    def _assert_left_maybe_on(self, response: HttpResponse) -> None:
        self.assertEqual(response.status_code, 502)
        self.assertIn("may now be on", self._json(response)["error"])
        # The account may have changed, so the owner is told as for any enabled token.
        self.notice.assert_called_once_with(username="alice", change="An OTP token on your account was enabled.")
        self.assertEqual(self.request.session.session_key, self.session_key)

    def test_a_rollback_that_fails_may_have_left_the_token_on(self):
        # "No modifications" too: a replica that has not seen the enable yet answers that.
        for rollback_error in (
            exceptions.FreeIPAError("boom", 500),
            exceptions.BadRequest("no modifications to be performed", 4202),
        ):
            with (
                self.subTest(error=str(rollback_error)),
                self.assertLogs("core.views_settings.otp", level="ERROR") as logs,
            ):
                response = self._reenable(
                    {"otp": "918273"},
                    password="S3cret-pass",
                    reauth_error=[None, exceptions.InvalidSessionPassword("bad", 401)],
                    mod_error=[None, rollback_error],
                )

                self._assert_left_maybe_on(response)
                for secret in ("918273", "S3cret-pass"):
                    self.assertNotIn(secret, "\n".join(logs.output))

    def test_an_enable_with_an_unknown_outcome_is_rolled_back(self):
        for error in (
            requests.exceptions.ConnectionError("dropped"),
            requests.exceptions.ReadTimeout("slow"),
            exceptions.FreeIPAError("Bad Gateway", 502),
            exceptions.BadRequest("an internal error has occurred", 903),
        ):
            with self.subTest(error=str(error)):
                response = self._reenable(mod_error=[error, None])

                self.assertEqual(response.status_code, 502)
                self.assertTrue(self._json(response)["error"].startswith("Cannot enable the token."))
                self.assertNotIn("now be on", self._json(response)["error"])
                self._assert_token_writes(False, True)
                self._assert_nothing_else_changed()

        with self.assertLogs("core.views_settings.otp", level="ERROR"):
            response = self._reenable(mod_error=requests.exceptions.ConnectionError("down"))
        self._assert_left_maybe_on(response)

    def test_a_refused_enable_is_not_rolled_back(self):
        for error in (
            exceptions.Denied("Insufficient access", 2100),
            exceptions.NotFound("token not found", 4001),
            exceptions.ValidationError("invalid", 3009),
            requests.exceptions.ConnectTimeout("never sent"),
        ):
            with self.subTest(error=type(error).__name__):
                response = self._reenable(mod_error=error)

                self.assertEqual(response.status_code, 502)
                self.assertTrue(self._json(response)["error"].startswith("Cannot enable the token."))
                self.assertNotIn("now be on", self._json(response)["error"])
                writes = self.client_mock.otptoken_mod.call_args_list
                self.assertEqual({write.kwargs["o_ipatokendisabled"] for write in writes}, {False})
                self._assert_nothing_else_changed()

    def test_a_token_enabled_meanwhile_is_left_on(self):
        # The owner elsewhere, or an admin, enabled it after the check: it is not ours to switch off.
        response = self._reenable(mod_error=[exceptions.BadRequest("no modifications to be performed", 4202)])

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            self._json(response)["error"], "This token is already on. Reload the page to see its current state."
        )
        self._assert_token_writes(False)
        self._assert_nothing_else_changed()

    def test_the_code_is_checked_on_the_host_that_enabled_the_token(self):
        # Another replica may not have the change yet, and would refuse the right code.
        with (
            override_settings(FREEIPA_HOST="ipa1.test,ipa2.test"),
            patch("python_freeipa.ClientMeta._login", autospec=True) as login,
        ):
            hosts: list[str] = []
            login.side_effect = lambda client, *_args: hosts.append(client.current_host)
            response = self._reenable(check_logins=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(hosts, ["ipa1.test", "ipa2.test"])

    def test_tokens_outside_their_validity_dates_do_not_count_as_enabled(self):
        def moment(value: str) -> list[dict[str, str]]:
            return [{"__datetime__": value}]

        for case, dates, counts in (
            ("expired", {"ipatokennotafter": moment("20210101000000Z")}, False),
            ("not yet valid", {"ipatokennotbefore": moment("29990101000000Z")}, False),
            (
                "valid",
                {
                    "ipatokennotbefore": moment("20200101000000Z"),
                    "ipatokennotafter": moment("29990101000000Z"),
                },
                True,
            ),
        ):
            with self.subTest(case):
                response = self._call(
                    settings_otp_enable_api,
                    {"token": "t1"},
                    tokens=(("t1", True), ("t2", False, dates)),
                )

                # With no token that counts, the new token's code is asked for.
                self.assertEqual(response.status_code, 200 if counts else 400)

        # The last-token guard follows the same rule.
        tokens = (("t1", False), ("t2", False, {"ipatokennotafter": moment("20210101000000Z")}))
        self.assertEqual(self._call(settings_otp_disable_api, {"token": "t1"}, tokens=tokens).status_code, 400)
        self.assertEqual(self._call(settings_otp_delete_api, {"token": "t2"}, tokens=tokens).status_code, 200)

    def test_enabling_next_to_an_enabled_token_asks_for_no_new_code(self):
        response = self._call(settings_otp_enable_api, {"token": "t1"}, tokens=(("t1", True), ("t2", False)))

        self.assertEqual(response.status_code, 200)
        self.reauth_client.assert_called_once_with("alice", "pw", first_host=None)
        self._assert_token_writes(False)

    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=2, AUTH_RATE_LIMIT_LOGIN_LIMIT=100)
    def test_wrong_codes_are_counted_like_wrong_passwords(self):
        statuses = []
        for _ in range(3):
            response = self._reenable(reauth_error=[None, exceptions.InvalidSessionPassword("bad", 401)])
            statuses.append(response.status_code)
            # What PasswordGuessReservationMiddleware does after each request.
            release_password_guess_reservations(self.request)

        self.assertEqual(statuses, [400, 400, 429])
        self.client_mock.otptoken_mod.assert_not_called()

    @override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=1)
    def test_a_throttled_code_check_disables_the_token_again(self):
        response = self._reenable()

        self.assertEqual(response.status_code, 429)
        self._assert_token_writes(False, True)
        self._assert_nothing_else_changed()

    def test_rename_updates_token_description(self):
        response = self._call(settings_otp_rename_api, {"token": "t1", "description": "  laptop  "})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        self.client_mock.otptoken_mod.assert_called_once_with(a_ipatokenuniqueid="t1", o_description="laptop")

    def test_rename_without_modifications_is_success(self):
        response = self._call(
            settings_otp_rename_api,
            {"token": "t1", "description": "laptop"},
            mod_error=exceptions.BadRequest("no modifications to be performed", 400),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})

    def test_rename_reports_freeipa_failure(self):
        response = self._call(
            settings_otp_rename_api,
            {"token": "t1", "description": "laptop"},
            mod_error=exceptions.FreeIPAError("boom", 500),
        )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._json(response), {"ok": False, "error": "Cannot rename the token."})

    def test_enable_and_disable_toggle_token(self):
        for view, disabled in (
            (settings_otp_enable_api, False),
            (settings_otp_disable_api, True),
        ):
            with self.subTest(view=view.__name__):
                response = self._call(view, {"token": "t1"}, tokens=(("t1", not disabled), ("t2", False)))

                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._json(response), {"ok": True})
                self.client_mock.otptoken_mod.assert_called_once_with(
                    a_ipatokenuniqueid="t1",
                    o_ipatokendisabled=disabled,
                )

    def test_enable_and_disable_report_freeipa_failure(self):
        for view, verb in (
            (settings_otp_enable_api, "enable"),
            (settings_otp_disable_api, "disable"),
        ):
            with self.subTest(view=view.__name__):
                response = self._call(
                    view,
                    {"token": "t1"},
                    mod_error=exceptions.FreeIPAError("ipa says no", 500),
                    tokens=(("t1", verb == "enable"), ("t2", False)),
                )

                self.assertEqual(response.status_code, 502)
                self.assertEqual(self._json(response), {"ok": False, "error": f"Cannot {verb} the token. ipa says no"})

    def test_delete_removes_token(self):
        response = self._call(
            settings_otp_delete_api, {"token": "t1"}, tokens=(("t1", False), ("t2", False))
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response), {"ok": True})
        self.client_mock.otptoken_del.assert_called_once_with(a_ipatokenuniqueid="t1")

    def test_delete_and_disable_refuse_the_last_enabled_token(self):
        # FreeIPA's own guard never fires for the service account, so Astra must enforce it.
        for view, verb in (
            (settings_otp_delete_api, "delete"),
            (settings_otp_disable_api, "disable"),
        ):
            # A disabled second token does not count as a way to still log in with 2FA.
            for tokens in ((("t1", False),), (("t1", False), ("t2", True))):
                with self.subTest(view=view.__name__, tokens=tokens):
                    response = self._call(view, {"token": "t1"}, tokens=tokens)

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        self._json(response),
                        {"ok": False, "error": f"Sorry, you cannot {verb} your last active token."},
                    )
                    self.client_mock.otptoken_del.assert_not_called()
                    self.client_mock.otptoken_mod.assert_not_called()

    def test_last_token_check_and_the_freeipa_write_happen_under_one_per_user_lock(self):
        # Two parallel requests for different tokens must not both pass the "another token is enabled" check.
        seen: dict[str, list[str]] = {}

        @contextmanager
        def recording_lock(key: str, *, wait: bool = True) -> Iterator[bool]:
            seen["key"] = [key]
            seen["on_acquire"] = [call[0] for call in self.client_mock.method_calls]
            yield True
            seen["on_release"] = [call[0] for call in self.client_mock.method_calls]

        for view, write in ((settings_otp_delete_api, "otptoken_del"), (settings_otp_disable_api, "otptoken_mod")):
            with self.subTest(view=view.__name__):
                seen.clear()
                with patch("core.views_settings.otp.advisory_xact_lock", recording_lock):
                    response = self._call(view, {"token": "t1"}, tokens=(("t1", False), ("t2", False)))

                self.assertEqual(response.status_code, 200)
                self.assertIn("alice", seen["key"][0])
                self.assertEqual(seen["on_acquire"], [])
                self.assertIn("otptoken_find", seen["on_release"])
                self.assertIn(write, seen["on_release"])

    def test_disabled_token_can_be_deleted_even_when_no_token_is_enabled(self):
        for tokens in ((("t1", True),), (("t1", True), ("t2", False))):
            with self.subTest(tokens=tokens):
                response = self._call(settings_otp_delete_api, {"token": "t1"}, tokens=tokens)

                self.assertEqual(response.status_code, 200)
                self.client_mock.otptoken_del.assert_called_once_with(a_ipatokenuniqueid="t1")

    def test_last_token_guard_does_not_apply_to_enable_and_rename(self):
        response = self._call(settings_otp_enable_api, {"token": "t1", "otp": "123456"}, tokens=(("t1", True),))
        self.assertEqual(response.status_code, 200)

        response = self._call(
            settings_otp_rename_api, {"token": "t1", "description": "laptop"}, password=None
        )
        self.assertEqual(response.status_code, 200)

    def test_delete_reports_freeipa_failure(self):
        response = self._call(
            settings_otp_delete_api,
            {"token": "t1"},
            del_error=exceptions.FreeIPAError("boom", 500),
            tokens=(("t1", False), ("t2", False)),
        )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(self._json(response), {"ok": False, "error": "Cannot delete the token."})

    def test_enable_disable_and_delete_require_the_password(self):
        # The service account performs these, so without a password check a stolen session could drop 2FA.
        for view in (
            settings_otp_enable_api,
            settings_otp_disable_api,
            settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__, case="missing"):
                response = self._call(view, {"token": "t1"}, password=None)

                self.assertEqual(response.status_code, 400)
                self.assertIn("password", self._json(response)["errors"])
                self.client_mock.otptoken_mod.assert_not_called()
                self.client_mock.otptoken_del.assert_not_called()

            with self.subTest(view=view.__name__, case="wrong"):
                response = self._call(
                    view,
                    {"token": "t1"},
                    reauth_error=exceptions.InvalidSessionPassword("bad password", 401),
                )

                self.assertEqual(response.status_code, 400)
                self.assertIn("password", self._json(response)["errors"])
                self.client_mock.otptoken_mod.assert_not_called()
                self.client_mock.otptoken_del.assert_not_called()

    def test_token_action_reauthentication_appends_the_current_otp_to_the_password(self):
        response = self._call(
            settings_otp_disable_api,
            {"token": "t1", "otp": "123456"},
            tokens=(("t1", False), ("t2", False)),
        )

        self.assertEqual(response.status_code, 200)
        self.reauth_client.assert_called_once_with("alice", "pw123456", first_host=None)

    def test_rename_does_not_ask_for_the_password(self):
        response = self._call(
            settings_otp_rename_api, {"token": "t1", "description": "laptop"}, password=None
        )

        self.assertEqual(response.status_code, 200)
        self.reauth_client.assert_not_called()

    @override_settings(AUTH_RATE_LIMIT_LOGIN_LIMIT=2)
    def test_token_action_reauthentication_counts_against_the_password_guess_budget(self):
        statuses = [
            self._call(
                settings_otp_delete_api,
                {"token": "t1"},
                reauth_error=exceptions.InvalidSessionPassword("bad password", 401),
            ).status_code
            for _ in range(3)
        ]

        self.assertEqual(statuses, [400, 400, 429])
        self.client_mock.otptoken_del.assert_not_called()

    @override_settings(AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT=2)
    def test_a_spent_write_budget_stops_token_actions_before_any_freeipa_lookup(self):
        # An unknown token id must cost budget too, or looping on one loads FreeIPA without limit.
        for view in (
            settings_otp_rename_api,
            settings_otp_enable_api,
            settings_otp_disable_api,
            settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                clear_rate_limit(scope="settings.freeipa_write", key_parts=["alice"])
                data = {"token": "bobs-token", "description": "mine now"}
                statuses = [self._call(view, data).status_code for _ in range(2)]

                response = self._call(view, data)

                self.assertEqual([*statuses, response.status_code], [404, 404, 429])
                self.client_mock.otptoken_find.assert_not_called()

    @override_settings(AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT=1)
    def test_an_invalid_token_action_does_not_spend_the_write_budget(self):
        self.assertEqual(self._call(settings_otp_enable_api, {}).status_code, 400)

        self.assertEqual(self._call(settings_otp_enable_api, {"token": "t1"}).status_code, 200)

    def test_token_change_is_refused_at_once_while_another_one_is_running(self):
        # Waiting for the lock would hold an app thread for as long as FreeIPA takes to answer the holder.
        other_connection = connections.create_connection(DEFAULT_DB_ALIAS)
        self.addCleanup(other_connection.close)
        other_connection.set_autocommit(False)
        with other_connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ["otp_token:alice"])
        with connection.cursor() as cursor:
            # A request that does wait fails here instead of hanging the suite.
            cursor.execute("SET LOCAL lock_timeout = '2s'")

        for view in (settings_otp_enable_api, settings_otp_disable_api, settings_otp_delete_api):
            with self.subTest(view=view.__name__):
                response = self._call(view, {"token": "t1"}, tokens=(("t1", False), ("t2", False)))

                self.assertEqual(response.status_code, 409)
                self.assertEqual(
                    self._json(response),
                    {"ok": False, "error": "Another change to your tokens is in progress. Please try again."},
                )
                self.assertEqual(self.client_mock.method_calls, [])
                self.reauth_client.assert_not_called()

    def test_token_actions_require_token(self):
        for view in (
            settings_otp_rename_api,
            settings_otp_enable_api,
            settings_otp_disable_api,
            settings_otp_delete_api,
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
            settings_otp_rename_api,
            settings_otp_enable_api,
            settings_otp_disable_api,
            settings_otp_delete_api,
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
            settings_otp_rename_api,
            settings_otp_enable_api,
            settings_otp_disable_api,
            settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                response = self._call(view, {"token": "t1", "description": "laptop"}, with_country=False)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(self._json(response), {"ok": False, "error": COUNTRY_REQUIRED_MESSAGE})
                self.client_mock.otptoken_mod.assert_not_called()
                self.client_mock.otptoken_del.assert_not_called()

    def test_token_actions_reject_get(self):
        for view in (
            settings_otp_rename_api,
            settings_otp_enable_api,
            settings_otp_disable_api,
            settings_otp_delete_api,
        ):
            with self.subTest(view=view.__name__):
                request = RequestFactory().get("/api/v1/settings/otp/")
                request.user = self._auth_user()

                response = view(request)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(self._json(response), {"ok": False, "error": "Method not allowed."})


class SelfServiceOTPFormsConsolidationTests(TestCase):
    def test_selfservice_otp_fields_use_shared_otp_field_primitive(self) -> None:
        otp_add_form = OTPAddForm()
        expected_add_otp = make_otp_field(
            help_text="If your account already has OTP enabled, enter your current OTP.",
        )
        self.assertEqual(otp_add_form.fields["otp"].label, expected_add_otp.label)
        self.assertEqual(otp_add_form.fields["otp"].help_text, expected_add_otp.help_text)
        self.assertEqual(otp_add_form.fields["otp"].required, expected_add_otp.required)

        with patch("core.forms_security.password_min_length", autospec=True, return_value=None):
            password_change_form = PasswordChangeFreeIPAForm()
        expected_change_otp = make_otp_field(
            help_text="If your account has OTP enabled, enter your current OTP.",
        )
        self.assertEqual(password_change_form.fields["otp"].label, expected_change_otp.label)
        self.assertEqual(password_change_form.fields["otp"].help_text, expected_change_otp.help_text)
        self.assertEqual(password_change_form.fields["otp"].required, expected_change_otp.required)
