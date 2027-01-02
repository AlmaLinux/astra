
import logging
from unittest.mock import patch

import requests
from django.http import HttpResponse
from django.test import Client, TestCase
from python_freeipa import exceptions

from core.freeipa.auth_backend import INVALID_CREDENTIALS_MESSAGE, SESSION_CREDENTIAL_FINGERPRINT_KEY
from core.freeipa.client import _FreeIPATimeoutSession, build_freeipa_client
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import patch_freeipa_users


class FreeIPABackendBehaviorTests(TestCase):
    def _post_login(
        self, client: Client, typed_username: str, user_data: dict[str, list[object]], service_view: FreeIPAUser
    ) -> HttpResponse:
        with (
            patch("core.freeipa.client.ClientMeta", autospec=True),
            patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True, return_value=user_data),
            patch_freeipa_users(service_view),
        ):
            return client.post("/login/", data={"username": typed_username, "password": "pw"})

    def test_login_binds_cycled_session_to_normalized_username_and_password_date(self) -> None:
        client = Client()
        client.session.save()
        session_key_before = client.session.session_key
        # The login-time record (read as the user) and the service-account record can differ in shape;
        # only the latter is what the session-restore middleware compares against.
        user_view = {"uid": ["alice"], "krbLastPwdChange": [{"__datetime__": "20250101000000Z"}]}
        service_view = FreeIPAUser("alice", {"uid": ["alice"], "krbLastPwdChange": ["20260201000000Z"]})

        response = self._post_login(client, "Alice", user_view, service_view)

        self.assertEqual(response.status_code, 302)
        session = client.session
        self.assertEqual(session["_freeipa_username"], "alice")
        self.assertEqual(session[SESSION_CREDENTIAL_FINGERPRINT_KEY], "20260201000000Z")
        self.assertNotEqual(session.session_key, session_key_before)
        # The login page redirects only users the middleware restores from that session.
        with patch_freeipa_users(service_view):
            self.assertEqual(client.get("/login/").status_code, 302)

    def test_login_rejected_by_confirm_login_allowed_leaves_session_anonymous(self) -> None:
        client = Client()
        client.session.save()
        session_key_before = client.session.session_key
        user_view = {"uid": ["alice"], "nsaccountlock": [True]}
        service_view = FreeIPAUser("alice", {"uid": ["alice"], "nsaccountlock": [True]})

        response = self._post_login(client, "alice", user_view, service_view)

        self.assertEqual(response.status_code, 200)
        self.assertIn("This account is inactive.", response.context["form"].non_field_errors())
        self.assertEqual(client.session.session_key, session_key_before)
        self.assertNotIn("_freeipa_username", client.session)
        with patch_freeipa_users(service_view):
            self.assertEqual(client.get("/login/").status_code, 200)

    def test_login_connection_error_shows_only_freeipa_unavailable_message(self) -> None:
        client = Client()

        with patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            side_effect=requests.exceptions.ConnectionError(),
        ):
            response = client.post(
                "/login/",
                data={"username": "alice", "password": "pw"},
            )

        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        errors = form.non_field_errors()
        self.assertEqual(len(errors), 1)
        self.assertIn(
            "We cannot sign you in right now because AlmaLinux Accounts is temporarily unavailable. "
            "Please try again in a few minutes.",
            errors,
        )
        self.assertNotIn(
            "Please enter a correct username and password. Note that both fields may be case-sensitive.",
            errors,
        )

    def test_login_failures_say_no_more_than_needed_and_never_log_the_password(self) -> None:
        password = "s3cret-Passw0rd"
        for case, freeipa_login, message in (
            ("unauthorized", exceptions.Unauthorized("kerberos detail", 401), INVALID_CREDENTIALS_MESSAGE),
            ("bad request", exceptions.BadRequest("ldap detail", 400), "Login failed due to a FreeIPA error."),
            ("unexpected", RuntimeError("socket detail"), "Login failed due to an internal error."),
            # FreeIPA took the password but did not return the user's record.
            ("no record", None, INVALID_CREDENTIALS_MESSAGE),
        ):
            with (
                self.subTest(case=case),
                patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True, side_effect=freeipa_login),
                patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True, return_value=None),
                self.assertLogs("core", level="DEBUG") as captured,
            ):
                response = Client().post("/login/", data={"username": "alice", "password": password})

                self.assertEqual(response.context["form"].non_field_errors(), [message])
                self.assertNotIn("_freeipa_username", response.wsgi_request.session)
                logged = "\n".join(logging.Formatter().format(record) for record in captured.records)
                self.assertNotIn(password, logged)

    def test_login_invalid_credentials_emits_warning_with_username(self) -> None:
        client = Client()

        with (
            patch(
                "core.freeipa.auth_backend.get_freeipa_client",
                autospec=True,
                side_effect=exceptions.InvalidSessionPassword,
            ),
            self.assertLogs("core.views_auth", level="WARNING") as captured,
        ):
            response = client.post(
                "/login/",
                data={"username": "alice", "password": "wrong-password"},
            )

        self.assertEqual(response.status_code, 200)
        combined = "\n".join(captured.output)
        self.assertIn("Login failed", combined)
        self.assertIn("reason=invalid_credentials", combined)
        self.assertIn("username=alice", combined)

    def test_login_rate_limited_emits_rate_limited_reason_not_invalid_credentials(self) -> None:
        client = Client()

        with (
            patch("core.auth_throttle.charge_counter", return_value=False),
            self.assertLogs("core.views_auth", level="INFO") as captured,
        ):
            response = client.post(
                "/login/",
                data={"username": "alice", "password": "wrong-password"},
            )

        self.assertEqual(response.status_code, 429)
        combined = "\n".join(captured.output)
        self.assertIn("reason=rate_limited", combined)
        self.assertNotIn("reason=invalid_credentials", combined)

    def test_add_to_group_is_idempotent_when_already_member(self) -> None:
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "memberof_group": ["almalinux-individual"],
            },
        )

        # FreeIPA sometimes reports "already a member" as a structured failure.
        # Extending an active membership should tolerate this and proceed.
        freeipa_duplicate_member_response = {
            "failed": {
                "member": {
                    "user": ["This entry is already a member"],
                    "group": [],
                    "service": [],
                    "idoverrideuser": [],
                }
            }
        }

        with (
            patch(
                "core.freeipa.user.with_freeipa_service_client_retry",
                autospec=True,
                return_value=freeipa_duplicate_member_response,
            ),
            patch("core.freeipa.user.invalidate_user_cache", autospec=True),
            patch("core.freeipa.group.invalidate_group_cache", autospec=True),
            patch("core.freeipa.group.invalidate_groups_list_cache", autospec=True),
            patch(
                "core.freeipa.group.FreeIPAGroup.get",
                autospec=True,
                return_value=FreeIPAGroup("almalinux-individual", {"cn": ["almalinux-individual"], "member_user": ["alice"]}),
            ),
            patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=alice),
        ):
            alice.add_to_group("almalinux-individual")

    def test_freeipa_client_injects_timeout_session(self) -> None:
        class FakeClient:
            def __init__(self, host: str | None = None, verify_ssl: bool = True) -> None:
                self.host = host
                self.verify_ssl = verify_ssl
                self._session = None

        with patch("core.freeipa.client.ClientMeta", new=FakeClient):
            client = build_freeipa_client()

        self.assertIsInstance(client._session, _FreeIPATimeoutSession)
        # (connect, read): a black-holed host frees the worker after the short connect timeout.
        self.assertEqual(client._session.default_timeout, (3, 10))
