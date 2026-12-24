
import re
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import quote, unquote

from django.conf import settings
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from python_freeipa import exceptions

from core.freeipa.utils import _user_cache_key
from core.models import AccountInvitation
from core.password_reset import normalize_last_password_change
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users
from core.tokens import make_password_reset_token, read_password_reset_token
from core.views_auth import PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY


class PasswordResetFlowTests(TestCase):
    def test_password_reset_get_renders_vue_shell_contract(self) -> None:
        response = self.client.get(reverse("password-reset"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-auth-recovery-password-reset-root=""')
        self.assertContains(response, "src/entrypoints/authRecovery.ts")
        self.assertNotContains(response, "json_script")
        self.assertNotContains(response, 'id="auth-recovery-initial-payload"')
        self.assertContains(
            response,
            f'data-auth-recovery-password-reset-api-url="{reverse("api-password-reset-request")}"',
        )
        self.assertContains(
            response,
            f'data-auth-recovery-password-reset-login-url="{reverse("login")}"',
        )
        self.assertNotContains(response, 'id="id_username_or_email"')

        api_response = self.client.get(reverse("api-password-reset-request"))
        self.assertEqual(api_response.status_code, 200)
        form = api_response.json()["form"]
        self.assertFalse(form["is_bound"])
        self.assertEqual(form["fields"][0]["name"], "username_or_email")

    def test_password_reset_page_is_a_get_only_shell(self) -> None:
        response = self.client.post(reverse("password-reset"), data={"username_or_email": "alice"})

        self.assertEqual(response.status_code, 405)

    def test_password_reset_api_paths_require_auth(self) -> None:
        # The public "/password-reset" prefix must not leak onto API paths.
        blocked_response = self.client.get("/api/v1/password-reset/probe", HTTP_ACCEPT="application/json")

        self.assertEqual(blocked_response.status_code, 403)
        self.assertEqual(blocked_response.json(), {"ok": False, "error": "Authentication required."})

    def test_normalize_last_password_change_noncanonical_dict_repr_returns_original(self) -> None:
        noncanonical_repr = "{'__datetime__': '20260323074752Z',}"
        self.assertEqual(normalize_last_password_change(noncanonical_repr), noncanonical_repr)

    def test_password_reset_email_template_exists(self):
        from post_office.models import EmailTemplate

        self.assertTrue(EmailTemplate.objects.filter(name="password-reset").exists())

    def test_password_reset_success_email_template_exists(self):
        from post_office.models import EmailTemplate

        self.assertTrue(EmailTemplate.objects.filter(name="password-reset-success").exists())

    @override_settings(DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_password_reset_request_sends_email_for_existing_user(self):
        client = Client()

        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=user),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        self.assertEqual(queue_email_mock.call_count, 1)

        self.assertEqual(queue_email_mock.call_args.kwargs.get("template_name"), "password-reset")
        # Time-critical: it jumps the queue, and is dropped once the link in it has expired.
        self.assertEqual(queue_email_mock.call_args.kwargs["priority"], "high")
        expires_in = queue_email_mock.call_args.kwargs["expires_at"] - timezone.now()
        self.assertAlmostEqual(expires_in.total_seconds(), settings.PASSWORD_RESET_TOKEN_TTL_SECONDS, delta=60)
        ctx = queue_email_mock.call_args.kwargs.get("context", {})
        self.assertEqual(ctx.get("username"), "alice")
        self.assertIn("first_name", ctx)
        self.assertIn("last_name", ctx)
        self.assertIn("full_name", ctx)
        self.assertNotIn("displayname", ctx)
        reset_url = ctx.get("reset_url", "")
        # The request came in on "testserver"; links always use the configured public origin.
        self.assertTrue(reset_url.startswith(f"{settings.PUBLIC_BASE_URL}/"))
        self.assertIn("/password-reset/confirm/?token=", reset_url)
        msgs = [m.message for m in get_messages(resp.wsgi_request)]
        self.assertTrue(any("email" in m.lower() and "password" in m.lower() for m in msgs))

    @override_settings(DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_password_reset_email_includes_date_and_time_in_valid_until_utc(self) -> None:
        client = Client()

        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=user),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        context = queue_email_mock.call_args.kwargs["context"]
        self.assertRegex(context["valid_until_utc"], r"^[A-Z][a-z]{2} \d{2}, \d{4} \d{2}:\d{2} \(UTC\)$")

    def test_password_reset_request_does_not_send_for_unknown_user(self):
        client = Client()

        with (
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=None),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "does-not-exist"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        queue_email_mock.assert_not_called()

    def test_password_reset_request_logs_structured_extra_when_email_send_fails(self) -> None:
        client = Client()

        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=user),
            patch("core.views_auth.send_password_reset_email", autospec=True, side_effect=RuntimeError("boom")),
            patch("core.views_auth.logger.exception", autospec=True) as mocked_log,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        mocked_log.assert_called_once()

        log_kwargs = mocked_log.call_args.kwargs
        self.assertEqual(log_kwargs["extra"]["event"], "astra.auth.password_reset.email_send_failed")
        self.assertEqual(log_kwargs["extra"]["component"], "auth")
        self.assertEqual(log_kwargs["extra"]["outcome"], "error")
        self.assertEqual(log_kwargs["extra"]["username"], "alice")
        self.assertEqual(log_kwargs["extra"]["error_type"], "RuntimeError")
        self.assertEqual(log_kwargs["extra"]["error_message"], "boom")
        self.assertIn("boom", log_kwargs["extra"]["error_repr"])
        self.assertEqual(log_kwargs["extra"]["error_args"], "('boom',)")

    @override_settings(DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_password_reset_request_embeds_pending_invitation_token_in_reset_token(self) -> None:
        client = Client()
        invitation = AccountInvitation.objects.create(
            email="invitee@example.com",
            full_name="Invitee",
            invited_by_username="committee",
        )

        session = client.session
        session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = str(invitation.invitation_token)
        session.save()

        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=user),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        reset_url = queue_email_mock.call_args.kwargs.get("context", {}).get("reset_url", "")
        token_match = re.search(r"token=([^\s&]+)", reset_url)
        self.assertIsNotNone(token_match)
        assert token_match is not None
        token = unquote(token_match.group(1))
        payload = read_password_reset_token(token)
        self.assertEqual(payload.get("i"), str(invitation.invitation_token))
        self.assertNotIn(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, client.session)

    @override_settings(DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_password_reset_request_omits_invalid_pending_invitation_token_from_reset_token(self) -> None:
        client = Client()

        session = client.session
        session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = "invalid-token"
        session.save()

        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=user),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        reset_url = queue_email_mock.call_args.kwargs.get("context", {}).get("reset_url", "")
        token_match = re.search(r"token=([^\s&]+)", reset_url)
        self.assertIsNotNone(token_match)
        assert token_match is not None
        token = unquote(token_match.group(1))
        payload = read_password_reset_token(token)
        self.assertNotIn("i", payload)

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_email_request_uses_canonical_lpc_source(self) -> None:
        client = Client()

        email_lookup_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        canonical_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323090000Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        otp_lookup_client = SimpleNamespace(otptoken_find=lambda **_kwargs: {"result": []})

        with (
            patch("core.password_reset.FreeIPAUser.find_by_email", autospec=True, return_value=email_lookup_user) as find_by_email,
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=canonical_user) as get_user,
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
        ):
            request_resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice@example.com"},
                follow=False,
            )

            self.assertEqual(request_resp.status_code, 200)

            reset_url = queue_email_mock.call_args.kwargs.get("context", {}).get("reset_url", "")
            token_match = re.search(r"token=([^\s&]+)", reset_url)
            self.assertIsNotNone(token_match)
            assert token_match is not None
            token = unquote(token_match.group(1))

            confirm_resp = client.get(reverse("api-password-reset-confirm") + f"?token={token}", follow=False)

        self.assertEqual(confirm_resp.status_code, 200)
        self.assertEqual(confirm_resp.json()["username"], "alice")
        self.assertEqual(find_by_email.call_count, 1)
        self.assertEqual(find_by_email.call_args.args[-1], "alice@example.com")
        self.assertGreaterEqual(get_user.call_count, 1)
        self.assertIn("alice", [call.args[-1] for call in get_user.call_args_list])

    def test_password_reset_request_by_email_does_not_send_when_canonical_user_lookup_returns_none(self) -> None:
        client = Client()

        email_lookup_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.password_reset.FreeIPAUser.find_by_email", autospec=True, return_value=email_lookup_user),
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=None),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice@example.com"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        queue_email_mock.assert_not_called()

    def test_password_reset_request_by_email_does_not_send_when_canonical_user_lookup_raises(self) -> None:
        client = Client()

        email_lookup_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.password_reset.FreeIPAUser.find_by_email", autospec=True, return_value=email_lookup_user),
            patch("core.password_reset.FreeIPAUser.get", autospec=True, side_effect=RuntimeError("ipa unavailable")),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice@example.com"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        queue_email_mock.assert_not_called()

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_repeated_email_resets_do_not_false_fail_on_lpc_drift(self) -> None:
        client = Client()

        email_lookup_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        canonical_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323090000Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        otp_lookup_client = SimpleNamespace(otptoken_find=lambda **_kwargs: {"result": []})

        with (
            patch("core.password_reset.FreeIPAUser.find_by_email", autospec=True, return_value=email_lookup_user),
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=canonical_user),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
        ):
            for _ in range(2):
                request_resp = client.post(
                    reverse("api-password-reset-request"),
                    data={"username_or_email": "alice@example.com"},
                    follow=False,
                )
                self.assertEqual(request_resp.status_code, 200)

                reset_url = queue_email_mock.call_args.kwargs.get("context", {}).get("reset_url", "")
                token_match = re.search(r"token=([^\s&]+)", reset_url)
                self.assertIsNotNone(token_match)
                assert token_match is not None
                token = unquote(token_match.group(1))

                confirm_resp = client.get(reverse("api-password-reset-confirm") + f"?token={token}", follow=False)
                self.assertEqual(confirm_resp.status_code, 200)
                self.assertEqual(confirm_resp.json()["username"], "alice")

        self.assertEqual(queue_email_mock.call_count, 2)

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_lpc_mismatch_logs_warning_with_identifiers(self) -> None:
        client = Client()
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "20260323090000Z",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323100000Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user),
            self.assertLogs("core.views_auth", level="WARNING") as log_capture,
        ):
            resp = client.get(reverse("api-password-reset-confirm") + f"?token={token}", follow=False)

        self.assertEqual(resp.status_code, 400)

        combined_logs = "\n".join(log_capture.output)
        self.assertIn("Password reset confirm rejected: token/user lpc mismatch", combined_logs)
        self.assertIn("username=alice", combined_logs)
        self.assertIn("token_email=alice@example.com", combined_logs)
        self.assertIn("user_email=alice@example.com", combined_logs)
        self.assertIn("token_lpc=20260323090000Z", combined_logs)
        self.assertIn("user_lpc=20260323100000Z", combined_logs)

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_accepts_dict_repr_lpc_when_user_lpc_matches(self) -> None:
        client = Client()
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "{'__datetime__': '20260323074752Z'}",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323074752Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        otp_lookup_client = SimpleNamespace(otptoken_find=lambda **_kwargs: {"result": []})

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
        ):
            resp = client.get(reverse("api-password-reset-confirm") + f"?token={token}", follow=False)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["username"], "alice")

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_logs_info_for_token_parse_accept_and_completion(self) -> None:
        client = Client()
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "20260323074752Z",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323074752Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        svc_client = SimpleNamespace(
            current_host="ipa.test",
            user_mod=lambda *_args, **_kwargs: {"result": {"uid": ["alice"]}},
            otptoken_find=lambda **_kwargs: {"result": []},
        )
        pw_client = SimpleNamespace(change_password=lambda *_args, **_kwargs: True)

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=svc_client),
            patch("core.views_auth.build_freeipa_client", autospec=True, return_value=pw_client),
            patch("core.views_auth.send_password_reset_success_email", autospec=True),
            self.assertLogs("core.views_auth", level="INFO") as log_capture,
        ):
            post_resp = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={
                    "password": "S3curePassword!",
                    "password_confirm": "S3curePassword!",
                    "otp": "",
                },
                follow=False,
            )

        self.assertEqual(post_resp.status_code, 200)
        self.assertEqual(post_resp.json(), {"ok": True})

        combined_logs = "\n".join(log_capture.output)
        self.assertIn("Password reset confirm token parsed", combined_logs)
        self.assertIn("Password reset confirm accepted", combined_logs)
        self.assertIn("Password reset confirm completed", combined_logs)
        self.assertIn("username=alice", combined_logs)

    def test_password_reset_and_expired_change_drop_the_directory_list_that_holds_the_old_password_date(self) -> None:
        # A re-seeded per-user entry would carry the old krbLastPwdChange, ending the user's new session
        # and reviving old sessions and links.
        token = make_password_reset_token({"u": "alice", "e": "alice@example.com", "lpc": "20260323074752Z"})
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323074752Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        svc_client = SimpleNamespace(
            current_host="ipa.test",
            user_mod=lambda *_args, **_kwargs: {"result": {"uid": ["alice"]}},
            otptoken_find=lambda **_kwargs: {"result": []},
        )
        pw_client = SimpleNamespace(change_password=lambda *_args, **_kwargs: True)
        new_password = "S3curePassword!"
        requests = {
            "reset": (
                reverse("api-password-reset-confirm") + f"?token={token}",
                {"password": new_password, "password_confirm": new_password, "otp": ""},
            ),
            "expired": (
                reverse("api-password-expired"),
                {
                    "username": "alice",
                    "current_password": "old",
                    "new_password": new_password,
                    "confirm_new_password": new_password,
                },
            ),
        }
        for name, (url, data) in requests.items():
            with self.subTest(name):
                cache.set("freeipa_users_all", [{"uid": ["alice"]}])
                with (
                    patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user),
                    patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=svc_client),
                    patch("core.views_auth.build_freeipa_client", autospec=True, return_value=pw_client),
                    patch("core.views_auth.send_password_reset_success_email", autospec=True),
                    patch("core.forms_security.password_min_length", autospec=True, return_value=None),
                ):
                    response = Client().post(url, data=data)

                self.assertEqual(response.status_code, 200)
                self.assertIsNone(cache.get("freeipa_users_all"))

    def test_password_reset_request_by_email_logs_warning_when_canonical_lookup_returns_none(self) -> None:
        client = Client()

        email_lookup_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.password_reset.FreeIPAUser.find_by_email", autospec=True, return_value=email_lookup_user),
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=None),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
            self.assertLogs("core.password_reset", level="WARNING") as log_capture,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice@example.com"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})
        queue_email_mock.assert_not_called()

        combined_logs = "\n".join(log_capture.output)
        self.assertIn("Password reset lookup canonicalization failed", combined_logs)
        self.assertIn("identifier_type=email", combined_logs)
        self.assertIn("identifier=alice@example.com", combined_logs)
        self.assertIn("resolved_username=alice", combined_logs)

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_rejects_when_token_lpc_differs_from_current_user_lpc(self) -> None:
        client = Client()
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "20260323090000Z",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323100000Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user):
            resp = client.get(reverse("api-password-reset-confirm") + f"?token={token}", follow=False)

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.json()["error"],
            "Your password has changed since you requested this link. Please request a new password reset email.",
        )

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_get_renders_vue_shell_contract(self) -> None:
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        otp_lookup_client = SimpleNamespace(otptoken_find=lambda **_kwargs: {"result": []})

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
        ):
            page = self.client.get(f'{reverse("password-reset-confirm")}?token={token}', follow=False)
            response = self.client.get(f'{reverse("api-password-reset-confirm")}?token={token}', follow=False)

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'data-auth-recovery-password-reset-confirm-root=""')
        self.assertContains(
            page,
            f'data-auth-recovery-password-reset-confirm-api-url="{reverse("api-password-reset-confirm")}"',
        )
        self.assertContains(
            page,
            f'data-auth-recovery-password-reset-confirm-login-url="{reverse("login")}"',
        )
        self.assertNotContains(page, 'id="id_password"')
        self.assertNotContains(page, token)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["username"], "alice")
        self.assertFalse(payload["has_otp"])
        self.assertFalse(payload["form"]["is_bound"])
        self.assertEqual(
            [field["name"] for field in payload["form"]["fields"]],
            ["password", "password_confirm", "otp"],
        )

    @override_settings(
        PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60,
        AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=1,
        AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS=60,
    )
    def test_password_reset_confirm_html_get_rate_limits_repeated_requests_before_repeated_ipa_lookups(self) -> None:
        cache.clear()
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        otp_lookup_client = SimpleNamespace(otptoken_find=Mock(return_value={"result": []}))

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user) as find_user_mock,
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
        ):
            first_response = self.client.get(
                f'{reverse("api-password-reset-confirm")}?token={token}',
                REMOTE_ADDR="198.51.100.32",
                follow=False,
            )
            second_response = self.client.get(
                f'{reverse("api-password-reset-confirm")}?token={token}',
                REMOTE_ADDR="198.51.100.32",
                follow=False,
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 429)
        self.assertEqual(second_response.json()["error"], "Too many password reset attempts. Please try again later.")
        self.assertEqual(find_user_mock.call_count, 1)
        self.assertEqual(otp_lookup_client.otptoken_find.call_count, 1)

    @override_settings(
        PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60,
        AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=1,
        AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS=60,
    )
    def test_password_reset_confirm_html_post_rate_limits_repeated_requests_before_repeated_ipa_lookups(self) -> None:
        cache.clear()
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        otp_lookup_client = SimpleNamespace(otptoken_find=Mock(return_value={"result": []}))

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user) as find_user_mock,
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=otp_lookup_client),
        ):
            first_response = self.client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={
                    "password": "S3curePassword!",
                    "password_confirm": "MismatchPassword!",
                    "otp": "",
                },
                REMOTE_ADDR="198.51.100.33",
                follow=False,
            )
            second_response = self.client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={
                    "password": "S3curePassword!",
                    "password_confirm": "MismatchPassword!",
                    "otp": "",
                },
                REMOTE_ADDR="198.51.100.33",
                follow=False,
            )

        self.assertEqual(first_response.status_code, 400)
        self.assertEqual(second_response.status_code, 429)
        self.assertEqual(second_response.json()["error"], "Too many password reset attempts. Please try again later.")
        self.assertEqual(find_user_mock.call_count, 1)
        self.assertEqual(otp_lookup_client.otptoken_find.call_count, 1)

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_sets_new_password(self):
        client = Client()
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]))

        # Arrange: request reset (generates token inside email context).
        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        with (
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=user),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            resp = client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice"},
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        reset_url = queue_email_mock.call_args.kwargs.get("context", {}).get("reset_url", "")
        token_match = re.search(r"token=([^\s&]+)", reset_url)
        self.assertIsNotNone(token_match)
        assert token_match is not None
        token = unquote(token_match.group(1))

        # GET describes the password form.
        with patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=user):
            get_resp = client.get(reverse("api-password-reset-confirm") + f"?token={token}")
        self.assertEqual(get_resp.status_code, 200)
        self.assertEqual(get_resp.json()["username"], "alice")

        svc_client = SimpleNamespace(current_host="ipa.test")
        svc_client.user_mod = lambda *_args, **_kwargs: {"result": {"uid": ["alice"]}}

        pw_client = SimpleNamespace()
        pw_client.change_password = lambda *_args, **_kwargs: True

        # Sessions restore from this cache entry, so a reset must not leave the old password date in it.
        cache.set(_user_cache_key("alice"), {"uid": ["alice"], "krbLastPwdChange": ["20260101000000Z"]})

        with (
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=svc_client),
            patch("core.views_auth.build_freeipa_client", autospec=True, return_value=pw_client),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            post_resp = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={"password": "S3curePassword!", "password_confirm": "S3curePassword!", "otp": ""},
                follow=False,
            )

        self.assertEqual(post_resp.status_code, 200)
        self.assertEqual(post_resp.json(), {"ok": True})
        self.assertIsNone(cache.get(_user_cache_key("alice")))

        # Success email should be queued.
        self.assertGreaterEqual(queue_email_mock.call_count, 1)

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_rejects_reused_token_before_second_password_write(self) -> None:
        cache.clear()
        client = Client()
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "20260323074752Z",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323074752Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        svc_client = SimpleNamespace(
            current_host="ipa.test",
            user_mod=Mock(return_value={"result": {"uid": ["alice"]}}),
            otptoken_find=Mock(return_value={"result": []}),
        )
        pw_client = SimpleNamespace(change_password=Mock(return_value=True))

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=svc_client),
            patch("core.views_auth.build_freeipa_client", autospec=True, return_value=pw_client),
            patch("core.views_auth.send_password_reset_success_email", autospec=True) as send_success_email_mock,
        ):
            first_post = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={
                    "password": "S3curePassword!",
                    "password_confirm": "S3curePassword!",
                    "otp": "",
                },
                follow=False,
            )
            second_post = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={
                    "password": "DifferentS3curePassword!",
                    "password_confirm": "DifferentS3curePassword!",
                    "otp": "",
                },
                follow=False,
            )

        self.assertEqual(first_post.status_code, 200)
        self.assertEqual(second_post.status_code, 400)
        self.assertEqual(svc_client.user_mod.call_count, 1)
        self.assertEqual(pw_client.change_password.call_count, 1)
        send_success_email_mock.assert_called_once_with(username="alice", email="alice@example.com")

    @override_settings(
        PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60,
        AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=5,
        AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS=60,
    )
    def test_password_reset_confirm_reused_token_message_wins_after_html_gets(self) -> None:
        cache.clear()
        client = Client()
        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "20260323074752Z",
            }
        )
        current_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="20260323074752Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        svc_client = SimpleNamespace(
            current_host="ipa.test",
            user_mod=Mock(return_value={"result": {"uid": ["alice"]}}),
            otptoken_find=Mock(return_value={"result": []}),
        )
        pw_client = SimpleNamespace(change_password=Mock(return_value=True))

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=current_user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=svc_client),
            patch("core.views_auth.build_freeipa_client", autospec=True, return_value=pw_client),
            patch("core.views_auth.send_password_reset_success_email", autospec=True),
        ):
            client.get(f'{reverse("api-password-reset-confirm")}?token={token}', follow=False)
            first_post = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={
                    "password": "S3curePassword!",
                    "password_confirm": "S3curePassword!",
                    "otp": "",
                },
                follow=False,
            )
            client.get(f'{reverse("api-password-reset-confirm")}?token={token}', follow=False)
            second_post = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={
                    "password": "DifferentS3curePassword!",
                    "password_confirm": "DifferentS3curePassword!",
                    "otp": "",
                },
                follow=False,
            )

        self.assertEqual(first_post.status_code, 200)
        self.assertEqual(second_post.status_code, 400)
        self.assertEqual(
            second_post.json()["error"], "This password reset link is no longer valid. Please request a new one."
        )
        self.assertEqual(svc_client.user_mod.call_count, 1)
        self.assertEqual(pw_client.change_password.call_count, 1)

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_ignores_an_invitation_for_another_email(self) -> None:
        client = Client()
        invitation = AccountInvitation.objects.create(
            email="someone-else@example.com", invited_by_username="committee"
        )
        token = make_password_reset_token(
            {"u": "alice", "e": "alice@example.com", "lpc": "", "i": str(invitation.invitation_token)}
        )
        user = SimpleNamespace(
            username="alice", email="alice@example.com", last_password_change="", first_name="Alice",
            last_name="User", full_name="Alice User", is_superuser=False,
        )
        svc_client = SimpleNamespace(
            current_host="ipa.test",
            user_mod=lambda *_args, **_kwargs: {"result": {"uid": ["alice"]}},
            otptoken_find=lambda **_kwargs: {"result": []},
        )

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=svc_client),
            patch(
                "core.views_auth.build_freeipa_client",
                autospec=True,
                return_value=SimpleNamespace(change_password=lambda *_a, **_k: True),
            ),
            patch("core.password_reset.queue_templated_email", autospec=True),
        ):
            response = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={"password": "S3curePassword!", "password_confirm": "S3curePassword!", "otp": ""},
            )

        self.assertEqual(response.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertEqual(invitation.accepted_username, "")

    def test_password_reset_confirm_reconciles_invitation_from_token_context(self) -> None:
        client = Client()
        invitation = AccountInvitation.objects.create(
            email="alice@example.com",
            full_name="Invitee",
            invited_by_username="committee",
        )

        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "",
                "i": str(invitation.invitation_token),
            }
        )

        session = client.session
        session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = str(invitation.invitation_token)
        session.save()

        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        svc_client = SimpleNamespace(
            current_host="ipa.test",
            user_mod=lambda *_args, **_kwargs: {"result": {"uid": ["alice"]}},
            otptoken_find=lambda **_kwargs: {"result": []},
        )
        pw_client = SimpleNamespace(change_password=lambda *_args, **_kwargs: True)

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=svc_client),
            patch("core.views_auth.build_freeipa_client", autospec=True, return_value=pw_client),
            patch("core.password_reset.queue_templated_email", autospec=True),
        ):
            post_resp = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={"password": "S3curePassword!", "password_confirm": "S3curePassword!", "otp": ""},
                follow=False,
            )

        self.assertEqual(post_resp.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(invitation.accepted_username, "alice")
        self.assertNotIn(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, client.session)

    @override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60)
    def test_password_reset_confirm_invalid_password_retry_preserves_invitation_context(self) -> None:
        client = Client()
        invitation = AccountInvitation.objects.create(
            email="alice@example.com",
            full_name="Invitee",
            invited_by_username="committee",
        )

        token = make_password_reset_token(
            {
                "u": "alice",
                "e": "alice@example.com",
                "lpc": "",
                "i": str(invitation.invitation_token),
            }
        )

        session = client.session
        session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY] = str(invitation.invitation_token)
        session.save()

        user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )
        refreshed_user = SimpleNamespace(
            username="alice",
            email="alice@example.com",
            last_password_change="2026-02-24T00:00:00Z",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            is_superuser=False,
        )

        svc_client = SimpleNamespace(
            current_host="ipa.test",
            user_mod=Mock(return_value={"result": {"uid": ["alice"]}}),
            otptoken_find=Mock(return_value={"result": [{"ipatokenuniqueid": ["token-1"]}]}),
        )
        pw_client = SimpleNamespace(
            change_password=Mock(side_effect=[exceptions.PWChangeInvalidPassword, True]),
        )

        with (
            patch(
                "core.views_auth.find_user_for_password_reset",
                autospec=True,
                side_effect=[user, refreshed_user, refreshed_user],
            ),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=svc_client),
            patch("core.views_auth.build_freeipa_client", autospec=True, return_value=pw_client),
            patch("core.views_auth.send_password_reset_success_email", autospec=True),
        ):
            first_post = client.post(
                reverse("api-password-reset-confirm") + f"?token={token}",
                data={
                    "password": "S3curePassword!",
                    "password_confirm": "S3curePassword!",
                    "otp": "000000",
                },
                follow=False,
            )

            self.assertEqual(first_post.status_code, 400)
            retry_token = first_post.json()["token"]
            self.assertNotEqual(retry_token, token)
            retry_payload = read_password_reset_token(retry_token)
            self.assertEqual(retry_payload.get("i"), str(invitation.invitation_token))
            self.assertEqual(retry_payload.get("lpc"), refreshed_user.last_password_change)

            second_post = client.post(
                reverse("api-password-reset-confirm") + f"?token={retry_token}",
                data={
                    "password": "S3curePassword!",
                    "password_confirm": "S3curePassword!",
                    "otp": "000000",
                },
                follow=False,
            )

        self.assertEqual(second_post.status_code, 200)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(invitation.accepted_username, "alice")


class AdminPasswordResetEmailTests(TestCase):
    @override_settings(DEFAULT_FROM_EMAIL="noreply@example.com")
    def test_admin_send_password_reset_email(self):
        login_as_freeipa(self.client, "alice")

        from core.freeipa.user import FreeIPAUser

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"], "mail": ["alice@example.com"]})
        target_user = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "mail": ["bob@example.com"]})

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.user.FreeIPAUser.all", autospec=True, return_value=[admin_user, target_user]),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            url = reverse("admin:core_ipauser_send_password_reset", args=["bob"])
            resp = self.client.post(url, data={"post": "1"}, follow=False)

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(queue_email_mock.call_count, 1)
        ctx = queue_email_mock.call_args.kwargs.get("context", {})
        self.assertEqual(ctx.get("username"), "bob")
        self.assertIn("first_name", ctx)
        self.assertIn("last_name", ctx)
        self.assertIn("full_name", ctx)
        self.assertNotIn("displayname", ctx)
        self.assertTrue((ctx.get("reset_url") or "").startswith(f"{settings.PUBLIC_BASE_URL}/"))

    def test_admin_change_form_shows_password_reset_and_disable_otp_tools(self):
        login_as_freeipa(self.client, "alice")

        from core.freeipa.user import FreeIPAUser

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"], "mail": ["alice@example.com"]})
        target_user = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "mail": ["bob@example.com"]})

        class DummyClient:
            def user_find(self, **kwargs):
                return {"result": []}

            def otptoken_find(self, **kwargs):
                assert kwargs.get("o_ipatokenowner") == "bob"
                return {"result": [{"ipatokenuniqueid": ["token-1"]}]}

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.group.FreeIPAGroup.all", autospec=True, return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=DummyClient()),
        ):
            resp = self.client.get(reverse("admin:core_ipauser_change", args=["bob"]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Reset user's password")
        self.assertContains(resp, reverse("admin:core_ipauser_send_password_reset", args=["bob"]))
        self.assertContains(resp, "Disable user's OTP tokens")
        self.assertContains(resp, reverse("admin:core_ipauser_disable_otp_tokens", args=["bob"]))

        # Browsers drop a <form> nested in another, so the confirm modals' forms must be
        # rendered after the change form closes or their submit would save the user instead.
        content = resp.content.decode()
        change_form_start = content.index('id="ipauser_form"')
        change_form_markup = content[change_form_start : content.index("</form>", change_form_start)]
        self.assertIn('data-bs-target="#admin-password-reset-modal"', change_form_markup)
        self.assertIn('data-bs-target="#admin-disable-otp-modal"', change_form_markup)
        self.assertNotIn('id="admin-password-reset-modal"', change_form_markup)
        self.assertNotIn('id="admin-disable-otp-modal"', change_form_markup)
        self.assertIn('id="admin-password-reset-modal"', content)
        self.assertIn('id="admin-disable-otp-modal"', content)

    def test_admin_change_form_hides_disable_otp_when_none(self):
        login_as_freeipa(self.client, "alice")

        from core.freeipa.user import FreeIPAUser

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"], "mail": ["alice@example.com"]})
        target_user = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "mail": ["bob@example.com"]})

        class DummyClient:
            def user_find(self, **kwargs):
                return {"result": []}

            def otptoken_find(self, **kwargs):
                assert kwargs.get("o_ipatokenowner") == "bob"
                return {"result": []}

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.group.FreeIPAGroup.all", autospec=True, return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=DummyClient()),
        ):
            resp = self.client.get(reverse("admin:core_ipauser_change", args=["bob"]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Reset user's password")
        self.assertNotContains(resp, "Disable user's OTP tokens")

    def test_admin_disable_otp_tokens(self):
        login_as_freeipa(self.client, "alice")

        from core.freeipa.user import FreeIPAUser

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"], "mail": ["alice@example.com"]})
        target_user = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "mail": ["bob@example.com"]})

        class DummyClient:
            def __init__(self):
                self.disabled: list[str] = []

            def user_find(self, **kwargs):
                return {"result": []}

            def otptoken_find(self, **kwargs):
                assert kwargs.get("o_ipatokenowner") == "bob"
                return {
                    "result": [
                        {"ipatokenuniqueid": ["token-1"], "ipatokendisabled": [False]},
                        {"ipatokenuniqueid": ["token-2"], "ipatokendisabled": [True]},
                    ]
                }

            def otptoken_mod(self, *, a_ipatokenuniqueid: str, o_ipatokendisabled: bool):
                assert o_ipatokendisabled is True
                self.disabled.append(a_ipatokenuniqueid)

        dummy = DummyClient()

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=dummy),
        ):
            url = reverse("admin:core_ipauser_disable_otp_tokens", args=["bob"])
            resp = self.client.post(url, data={"post": "1"}, follow=False)

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(dummy.disabled, ["token-1", "token-2"])


class PasswordResetEmailPrivacyTests(TestCase):
    """The reset mails go to the user themselves, from anonymous requests where no viewer is set."""

    def test_private_user_keeps_their_name_in_both_reset_emails(self) -> None:
        from core.freeipa.client import clear_current_viewer_username
        from core.password_reset import send_password_reset_email, send_password_reset_success_email

        clear_current_viewer_username()
        private_data = {
            "uid": ["bob"],
            "givenname": ["Bob"],
            "sn": ["Builder"],
            "mail": ["bob@example.org"],
            "fasIsPrivate": ["TRUE"],
        }
        with (
            patch("django.core.cache.cache.get", return_value=private_data),
            patch("core.password_reset.queue_templated_email") as queue_mock,
        ):
            send_password_reset_email(username="bob", email="bob@example.org", last_password_change="x")
            send_password_reset_success_email(username="bob", email="bob@example.org")

        self.assertEqual(queue_mock.call_count, 2)
        for call in queue_mock.call_args_list:
            self.assertEqual(call.kwargs["context"]["first_name"], "Bob")
            self.assertEqual(call.kwargs["context"]["full_name"], "Bob Builder")


class PasswordResetSuccessEmailLinkTests(TestCase):
    def test_success_email_links_to_the_public_login_page(self) -> None:
        from core.password_reset import send_password_reset_success_email

        with (
            patch_freeipa_users(make_freeipa_user("bob", email="bob@example.org")),
            patch("core.password_reset.queue_templated_email") as queue_mock,
        ):
            send_password_reset_success_email(username="bob", email="bob@example.org")

        self.assertEqual(queue_mock.call_args.kwargs["context"]["login_url"], f"{settings.PUBLIC_BASE_URL}/login/")


def _user(username: str, *, lpc: str = "", email: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        username=username,
        email=email or f"{username}@example.com",
        last_password_change=lpc,
        first_name=username.title(),
        last_name="User",
        full_name=f"{username.title()} User",
        is_superuser=False,
    )


class _ResetBackend:
    """FreeIPA stand-in where setting the temp password moves the user's last-password-change stamp."""

    def __init__(self, *usernames: str, has_otp: bool = False, min_length: int = 8) -> None:
        self.lpc = {username: "0" for username in usernames}
        self.change_password = Mock(side_effect=exceptions.PWChangeInvalidPassword)
        self.user_mod = Mock(side_effect=self._user_mod)
        self.svc = SimpleNamespace(
            current_host="ipa.test",
            user_mod=self.user_mod,
            otptoken_find=Mock(return_value={"result": [{"ipatokenuniqueid": ["t"]}] if has_otp else []}),
            pwpolicy_show=Mock(return_value={"result": {"krbpwdminlength": [str(min_length)]}}),
        )
        self.pw_client = SimpleNamespace(change_password=self.change_password)

    def _user_mod(self, username: str, **_kwargs: object) -> dict[str, object]:
        self.lpc[username] = str(int(self.lpc[username]) + 1)
        return {"result": {"uid": [username]}}

    def find_user(self, username: str) -> SimpleNamespace:
        return _user(username, lpc=self.lpc[username])

    def token(self, username: str, **extra: str) -> str:
        return make_password_reset_token(
            {"u": username, "e": f"{username}@example.com", "lpc": self.lpc[username], **extra}
        )

    def patches(self):
        return (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, side_effect=self.find_user),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=self.svc),
            patch("core.views_auth.build_freeipa_client", autospec=True, return_value=self.pw_client),
        )


def _post_confirm(client: Client, token: str, *, otp: str = "", password: str = "S3curePassword!", ip: str = "198.51.100.50"):
    return client.post(
        reverse("api-password-reset-confirm") + f"?token={quote(token)}",
        data={"password": password, "password_confirm": password, "otp": otp},
        REMOTE_ADDR=ip,
        follow=False,
    )


@override_settings(
    PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60,
    AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=2,
    AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS=300,
)
class PasswordResetConfirmThrottleTests(TestCase):
    def test_regenerated_tokens_do_not_reset_the_per_user_budget(self) -> None:
        # Each wrong OTP mints a new token (new lpc); the budget must follow the username, not the token.
        backend = _ResetBackend("alice", has_otp=True)
        client = Client()
        token = backend.token("alice")
        find_patch, svc_patch, pw_patch = backend.patches()
        statuses = []
        with find_patch, svc_patch, pw_patch:
            for index in range(3):
                # A new address each time: only the username can tie these together.
                response = _post_confirm(client, token, otp="000000", ip=f"198.51.100.{60 + index}")
                statuses.append(response.status_code)
                token = response.json()["token"]

        self.assertEqual(statuses, [400, 400, 429])
        self.assertEqual(backend.user_mod.call_count, 2)
        self.assertEqual(backend.change_password.call_count, 2)

    def test_budget_is_shared_by_one_client_across_usernames(self) -> None:
        backend = _ResetBackend("alice", "bob", "carol")
        client = Client()
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch:
            statuses = [_post_confirm(client, backend.token(name)).status_code for name in ("alice", "bob", "carol")]

        self.assertEqual(statuses, [400, 400, 429])
        self.assertEqual(backend.user_mod.call_count, 2)

    @override_settings(AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=2, AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=50)
    def test_wrong_otps_are_charged_to_the_shared_account_failure_budget(self) -> None:
        backend = _ResetBackend("alice", has_otp=True)
        client = Client()
        token = backend.token("alice")
        find_patch, svc_patch, pw_patch = backend.patches()
        statuses = []
        with find_patch, svc_patch, pw_patch:
            for index in range(3):
                response = _post_confirm(client, token, otp="000000", ip=f"198.51.100.{70 + index}")
                statuses.append(response.status_code)
                token = response.json()["token"]

        self.assertEqual(statuses, [400, 400, 429])
        self.assertEqual(backend.change_password.call_count, 2)


@override_settings(
    PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60,
    PASSWORD_RESET_MAX_ATTEMPTS=3,
    AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=50,
    AUTH_RATE_LIMIT_ACCOUNT_FAILURE_LIMIT=50,
)
class PasswordResetLinkLifetimeTests(TestCase):
    def test_reissued_link_still_expires_with_the_original_one(self) -> None:
        backend = _ResetBackend("alice")
        client = Client()
        start = time.time()
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_account_security_notice"):
            with patch("time.time", return_value=start):
                token = backend.token("alice")
            with patch("time.time", return_value=start + 50 * 60):
                first = _post_confirm(client, token)
            self.assertEqual(first.status_code, 400)
            calls_before = backend.user_mod.call_count
            # Only 20 minutes after the reissue, but 70 after the link was first sent.
            with patch("time.time", return_value=start + 70 * 60):
                late = _post_confirm(client, first.json()["token"])

        self.assertEqual(late.status_code, 400)
        self.assertIn("expired", late.json()["error"])
        self.assertEqual(backend.user_mod.call_count, calls_before)

    def test_link_chain_is_refused_after_the_attempt_limit_without_touching_freeipa(self) -> None:
        backend = _ResetBackend("alice")
        client = Client()
        token = backend.token("alice")
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_account_security_notice"):
            for _ in range(3):
                response = _post_confirm(client, token)
                self.assertEqual(response.status_code, 400)
                token = response.json()["token"]
            calls_before = backend.user_mod.call_count
            fourth = _post_confirm(client, token)

        self.assertEqual(fourth.status_code, 400)
        self.assertIn("request a new", fourth.json()["error"])
        self.assertEqual(backend.user_mod.call_count, calls_before)
        self.assertEqual(backend.change_password.call_count, 3)

    def test_failed_confirm_that_replaced_the_password_notifies_the_owner_once(self) -> None:
        backend = _ResetBackend("alice")
        client = Client()
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_account_security_notice") as notice:
            response = _post_confirm(client, backend.token("alice"))

        self.assertEqual(response.status_code, 400)
        notice.assert_called_once()
        self.assertEqual(notice.call_args.kwargs["username"], "alice")

    def test_failed_confirm_that_left_the_password_alone_sends_no_notice(self) -> None:
        backend = _ResetBackend("alice")
        backend.user_mod.side_effect = exceptions.FreeIPAError()
        client = Client()
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_account_security_notice") as notice:
            response = _post_confirm(client, backend.token("alice"))

        self.assertEqual(response.status_code, 400)
        notice.assert_not_called()

    def test_first_wrong_otp_retry_still_works(self) -> None:
        backend = _ResetBackend("alice", has_otp=True)
        backend.change_password.side_effect = [exceptions.PWChangeInvalidPassword(), True]
        client = Client()
        find_patch, svc_patch, pw_patch = backend.patches()
        with (
            find_patch,
            svc_patch,
            pw_patch,
            patch("core.views_auth.send_account_security_notice"),
            patch("core.views_auth.send_password_reset_success_email"),
        ):
            first = _post_confirm(client, backend.token("alice"), otp="000000")
            second = _post_confirm(client, first.json()["token"], otp="123456")

        self.assertEqual(first.status_code, 400)
        self.assertEqual(second.status_code, 200)


@override_settings(PASSWORD_RESET_TOKEN_TTL_SECONDS=60 * 60, AUTH_RATE_LIMIT_PASSWORD_RESET_LIMIT=50)
class PasswordResetConfirmFailureRecoveryTests(TestCase):
    def _retry_after(self, error: Exception, *, invitation: AccountInvitation | None = None) -> None:
        backend = _ResetBackend("alice")
        backend.change_password.side_effect = [error, True]
        client = Client()
        extra = {"i": str(invitation.invitation_token)} if invitation else {}
        token = backend.token("alice", **extra)
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_password_reset_success_email"):
            first = _post_confirm(client, token)
            self.assertEqual(first.status_code, 400)
            retry_token = first.json()["token"]
            self.assertNotEqual(retry_token, token)
            if invitation:
                self.assertEqual(read_password_reset_token(retry_token).get("i"), str(invitation.invitation_token))

            second = _post_confirm(client, retry_token)

        self.assertEqual(second.status_code, 200)
        self.assertEqual(backend.change_password.call_count, 2)

    def test_policy_rejection_hands_back_a_usable_token(self) -> None:
        self._retry_after(exceptions.PWChangePolicyError())

    def test_freeipa_error_hands_back_a_usable_token(self) -> None:
        self._retry_after(exceptions.FreeIPAError())

    def test_unexpected_error_hands_back_a_usable_token(self) -> None:
        self._retry_after(RuntimeError("boom"))

    def test_regenerated_token_keeps_the_invitation(self) -> None:
        invitation = AccountInvitation.objects.create(
            email="invitee@example.com", full_name="Invitee", invited_by_username="committee"
        )
        self._retry_after(exceptions.PWChangePolicyError(), invitation=invitation)

    def test_failed_temp_password_write_releases_the_link(self) -> None:
        backend = _ResetBackend("alice")
        backend.user_mod.side_effect = [exceptions.FreeIPAError(), {"result": {}}]
        backend.change_password.side_effect = [True]
        client = Client()
        token = backend.token("alice")
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch, patch("core.views_auth.send_password_reset_success_email"):
            first = _post_confirm(client, token)
            second = _post_confirm(client, first.json()["token"])

        self.assertEqual(first.status_code, 400)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(backend.user_mod.call_count, 2)

    def test_password_below_the_freeipa_minimum_is_rejected_before_any_password_write(self) -> None:
        backend = _ResetBackend("alice", min_length=8)
        client = Client()
        find_patch, svc_patch, pw_patch = backend.patches()
        with find_patch, svc_patch, pw_patch:
            response = _post_confirm(client, backend.token("alice"), password="Sh0rt!7")

        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.json()["errors"])
        backend.user_mod.assert_not_called()
        backend.change_password.assert_not_called()

    def test_weak_passwords_are_rejected_before_any_password_write(self) -> None:
        for weak in ("password", "12345678", "alice123"):
            with self.subTest(password=weak):
                backend = _ResetBackend("alice")
                client = Client()
                find_patch, svc_patch, pw_patch = backend.patches()
                with find_patch, svc_patch, pw_patch:
                    response = _post_confirm(client, backend.token("alice"), password=weak)

                self.assertEqual(response.status_code, 400)
                self.assertIn("password", response.json()["errors"])
                backend.user_mod.assert_not_called()
                backend.change_password.assert_not_called()


@override_settings(
    DEFAULT_FROM_EMAIL="noreply@example.com",
    FREEIPA_FILTERED_USERNAMES=frozenset({"admin", "svc"}),
)
class PasswordResetIneligibleAccountTests(TestCase):
    def _request_reset(self, identifier: str, user: SimpleNamespace | None, *, by_email: bool = False):
        with (
            patch("core.password_reset.FreeIPAUser.find_by_email", autospec=True, return_value=user if by_email else None),
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=user),
            patch("core.password_reset.queue_templated_email", autospec=True) as queue_email_mock,
        ):
            # A fresh client per call: the flashed messages stay in its session until a page renders them.
            response = Client().post(reverse("api-password-reset-request"), data={"username_or_email": identifier})
        messages = [m.message for m in get_messages(response.wsgi_request)]
        return response, messages, queue_email_mock

    def test_admin_and_service_accounts_get_the_same_answer_as_unknown_ones_and_no_email(self) -> None:
        _unknown_response, unknown_messages, _ = self._request_reset("nobody", None)
        ineligible = {
            "admins-group member": _user("root-ish"),
            "filtered username": _user("svc"),
        }
        ineligible["admins-group member"].is_superuser = True
        for label, user in ineligible.items():
            for identifier, by_email in ((user.username, False), (user.email, True)):
                with self.subTest(account=label, identifier=identifier):
                    response, messages, queue_email_mock = self._request_reset(identifier, user, by_email=by_email)

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), {"ok": True})
                    self.assertEqual(messages, unknown_messages)
                    queue_email_mock.assert_not_called()

    def test_regular_accounts_still_get_the_email(self) -> None:
        response, _messages, queue_email_mock = self._request_reset("alice", _user("alice"))

        self.assertEqual(response.status_code, 200)
        queue_email_mock.assert_called_once()

    def test_token_issued_before_the_account_became_ineligible_is_rejected(self) -> None:
        admin = _user("alice", lpc="0")
        token = make_password_reset_token({"u": "alice", "e": admin.email, "lpc": "0"})
        admin.is_superuser = True
        svc = SimpleNamespace(user_mod=Mock(), otptoken_find=Mock(return_value={"result": []}))

        with (
            patch("core.password_reset.FreeIPAUser.get", autospec=True, return_value=admin),
            patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=svc),
        ):
            response = _post_confirm(Client(), token)

        self.assertEqual(response.status_code, 400)
        svc.user_mod.assert_not_called()


@override_settings(
    AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT=5,
    AUTH_RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS=300,
    DEFAULT_FROM_EMAIL="noreply@example.com",
)
class PasswordResetRequestThrottleTests(TestCase):
    def _post(self, identifier: str, ip: str):
        return self.client.post(reverse("api-password-reset-request"), data={"username_or_email": identifier}, REMOTE_ADDR=ip)

    def test_one_client_cannot_mail_many_accounts(self) -> None:
        users = {f"user{n}": _user(f"user{n}") for n in range(6)}
        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, side_effect=lambda name: users[name]),
            patch("core.views_auth.send_password_reset_email", autospec=True) as send_mock,
        ):
            statuses = [self._post(name, "198.51.100.80").status_code for name in users]

        self.assertEqual(statuses, [200] * 5 + [429])
        self.assertEqual(send_mock.call_count, 5)

        # A throttled client is told only that; its input is not validated.
        refused = self._post("", "198.51.100.80")
        self.assertEqual(
            refused.json(), {"ok": False, "error": "Too many password reset attempts. Please try again later."}
        )

    def test_one_account_cannot_be_mailed_without_limit_from_many_clients(self) -> None:
        alice = _user("alice")
        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=alice),
            patch("core.views_auth.send_password_reset_email", autospec=True) as send_mock,
        ):
            responses = [
                self._post("alice" if index % 2 else "alice@example.com", f"198.51.100.{90 + index}")
                for index in range(6)
            ]

        self.assertEqual(send_mock.call_count, 2)
        # The throttled one must look exactly like a request for an unknown account.
        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=None),
            patch("core.views_auth.send_password_reset_email", autospec=True),
        ):
            unknown = self._post("nobody", "198.51.100.99")
        self.assertEqual(responses[-1].status_code, unknown.status_code)
        self.assertEqual(responses[-1].json(), unknown.json())
        last_messages = [m.message for m in get_messages(responses[-1].wsgi_request)]
        self.assertTrue(
            any(m.startswith("If an account exists for that username/email, a password reset email has been sent.") for m in last_messages)
        )
        # An address SES has blacklisted gets nothing, and this page is all that user sees.
        self.assertTrue(any("If nothing arrives, contact support." in m for m in last_messages))


@override_settings(
    AUTH_RATE_LIMIT_PASSWORD_RESET_REQUEST_LIMIT=100,
    DEFAULT_FROM_EMAIL="noreply@example.com",
)
class PasswordResetTargetCooldownPurgeTests(TestCase):
    def test_the_cooldown_survives_a_purge(self) -> None:
        alice = _user("alice")
        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=alice),
            patch("core.views_auth.send_password_reset_email", autospec=True) as send_mock,
        ):
            responses = [
                self.client.post(
                    reverse("api-password-reset-request"),
                    data={"username_or_email": "alice"},
                    REMOTE_ADDR=f"198.51.100.{index + 1}",
                )
                for index in range(2)
            ]
            # The hourly purge must not drop a counter whose window is still running.
            call_command("purge_rate_limit_counters")
            after_purge = self.client.post(
                reverse("api-password-reset-request"),
                data={"username_or_email": "alice"},
                REMOTE_ADDR="198.51.100.200",
            )

        self.assertEqual(send_mock.call_count, 2)
        self.assertEqual([r.status_code for r in responses], [200] * 2)
        self.assertEqual(after_purge.json(), {"ok": True})
