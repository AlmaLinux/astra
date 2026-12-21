from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import AccountInvitation
from core.views_auth import PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY

# Longer than Python's integer-string limit, so json.loads raises a plain ValueError.
_HUGE_INTEGER_BODY = '{"receipt": ' + "1" * 4301 + "}"


@override_settings(REGISTRATION_OPEN=True)
class HugeIntegerBodyTests(TestCase):
    """A body json.loads refuses with ValueError must read as unreadable JSON (a 400), never a 500."""

    def test_anonymous_json_endpoints_answer_400_json(self) -> None:
        for name in ("api-password-reset-request", "api-register"):
            with self.subTest(name):
                response = self.client.post(reverse(name), data=_HUGE_INTEGER_BODY, content_type="application/json")

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response["Content-Type"], "application/json")

    def test_ballot_verify_reads_it_as_a_missing_receipt(self) -> None:
        response = self.client.post(
            reverse("api-ballot-verify"), data=_HUGE_INTEGER_BODY, content_type="application/json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_valid_receipt"])


@override_settings(REGISTRATION_OPEN=True)
class MalformedInviteTokenTests(TestCase):
    """A malformed `invite` query value is ignored like an unknown one."""

    def test_login_ignores_a_nul_byte_invite(self) -> None:
        response = self.client.get("/login/?invite=%00")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, self.client.session)

    def test_registration_ignores_a_nul_byte_invite(self) -> None:
        response = self.client.get(reverse("api-register") + "?invite=%00")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY, self.client.session)

    def test_other_anonymous_query_values_with_a_nul_byte_never_answer_500(self) -> None:
        for name, query in (
            ("api-password-reset-confirm", "token=%00"),
            ("api-register-activate", "token=%00"),
            ("api-register-confirm", "username=%00"),
        ):
            with self.subTest(name):
                response = self.client.get(f"{reverse(name)}?{query}")

                self.assertLess(response.status_code, 500)

        response = self.client.post(
            reverse("api-register-confirm") + "?username=%00", data={}, content_type="application/json"
        )
        self.assertLess(response.status_code, 500)

    def test_a_real_invitation_token_still_resolves(self) -> None:
        invitation = AccountInvitation.objects.create(email="invitee@example.com", invited_by_username="committee")

        response = self.client.get(f"/login/?invite={invitation.invitation_token}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session[PENDING_ACCOUNT_INVITATION_TOKEN_SESSION_KEY], invitation.invitation_token)


class ApiUnhandledExceptionTests(TestCase):
    def test_an_unhandled_error_under_api_is_json_and_still_logged(self) -> None:
        client = Client(raise_request_exception=False)

        with (
            patch("core.views_auth.request_data", side_effect=RuntimeError("boom")),
            self.assertLogs("django.request", level="ERROR") as logs,
        ):
            response = client.post(reverse("api-password-reset-request"), data={})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"ok": False, "error": "Internal server error."})
        self.assertIn("Internal Server Error", logs.output[0])

    def test_an_unhandled_error_on_a_page_keeps_the_html_500(self) -> None:
        client = Client(raise_request_exception=False)

        with patch("core.views_auth.FreeIPALoginView.get_context_data", side_effect=RuntimeError("boom")):
            response = client.get("/login/")

        self.assertEqual(response.status_code, 500)
        self.assertNotEqual(response["Content-Type"], "application/json")
