from html.parser import HTMLParser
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

    def test_a_refused_login_keeps_the_username_and_waits_at_the_password(self) -> None:
        typed = 'alice"<b>'
        with patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad", 401),
        ), patch("core.auth_throttle.time.sleep"), patch("core.auth_throttle.FreeIPAUser.find_by_email", return_value=None):
            response = Client().post(reverse("login"), data={"username": typed, "password": "guess"})

        page = HTMLParser()
        inputs: dict[str, dict[str, str | None]] = {}
        page.handle_starttag = lambda tag, attrs: inputs.update({dict(attrs)["name"]: dict(attrs)}) if tag == "input" else None
        page.feed(response.content.decode())
        self.assertEqual(inputs["username"]["value"], typed)
        self.assertNotIn("autofocus", inputs["username"])
        self.assertIn("autofocus", inputs["password"])
        self.assertNotIn("value", inputs["password"])
        # A sentence, not a list with one item.
        self.assertNotContains(response, "errorlist")

        first_visit = Client().get(reverse("login")).content.decode()
        inputs.clear()
        page.feed(first_visit)
        self.assertIn("autofocus", inputs["username"])
        self.assertNotIn("autofocus", inputs["password"])

    def test_locked_account_gets_the_generic_message_and_the_log_says_locked(self) -> None:
        self._assert_generic_message_and_specific_log(exceptions.UserLocked("locked", 401), "account_locked")

    def test_disabled_account_gets_the_generic_message_and_the_log_says_disabled(self) -> None:
        self._assert_generic_message_and_specific_log(exceptions.Denied("denied", 401), "account_disabled")
