from unittest.mock import patch

from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from python_freeipa import exceptions

from core.freeipa.auth_backend import INVALID_CREDENTIALS_MESSAGE


class LoginRefusalMessageTests(TestCase):
    """A locked or disabled account must look like a wrong password to the person at the form."""

    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def _assert_generic_message_and_specific_log(self, error: Exception, expected_outcome: str) -> None:
        with (
            patch("core.freeipa.auth_backend.get_freeipa_client", autospec=True, side_effect=error),
            self.assertLogs("core.views_auth", level="WARNING") as logs,
        ):
            response = Client().post(reverse("login"), data={"username": "alice", "password": "guess"})

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn(INVALID_CREDENTIALS_MESSAGE, body)
        self.assertNotIn("account is locked", body)
        self.assertNotIn("Login denied", body)
        outcomes = [r.outcome for r in logs.records if getattr(r, "event", "") == "astra.auth.login.failed"]
        self.assertEqual(outcomes, [expected_outcome])

    def test_locked_account_gets_the_generic_message_and_the_log_says_locked(self) -> None:
        self._assert_generic_message_and_specific_log(exceptions.UserLocked("locked", 401), "account_locked")

    def test_disabled_account_gets_the_generic_message_and_the_log_says_disabled(self) -> None:
        self._assert_generic_message_and_specific_log(exceptions.Denied("denied", 401), "account_disabled")

    def test_security_txt_is_an_unknown_url(self) -> None:
        known_unknown = self.client.get("/.well-known/nothing-here.txt")
        security_txt = self.client.get("/.well-known/security.txt")

        self.assertEqual(security_txt.status_code, known_unknown.status_code)
        self.assertEqual(
            security_txt.headers["Location"].removesuffix("security.txt"),
            known_unknown.headers["Location"].removesuffix("nothing-here.txt"),
        )
