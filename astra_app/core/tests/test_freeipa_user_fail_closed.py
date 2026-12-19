from unittest.mock import MagicMock, patch

from django.test import TestCase

from core.freeipa.client import clear_current_viewer_username, set_current_viewer_username
from core.freeipa.user import FreeIPAUser

_PRIVATE_USER_DATA = {
    "uid": ["bob"],
    "givenname": ["Bob"],
    "sn": ["Builder"],
    "mail": ["bob@example.org"],
    "fasIsPrivate": ["TRUE"],
}


class PrivateUserRedactionFailsClosedTests(TestCase):
    def tearDown(self) -> None:
        clear_current_viewer_username()

    def test_private_user_is_redacted_when_there_is_no_viewer(self) -> None:
        clear_current_viewer_username()
        user = FreeIPAUser("bob", _PRIVATE_USER_DATA)
        self.assertEqual((user.email, user.first_name, user.last_name), ("", "", ""))

    def test_private_user_is_redacted_for_another_viewer(self) -> None:
        set_current_viewer_username("alice")
        self.assertEqual(FreeIPAUser("bob", _PRIVATE_USER_DATA).email, "")

    def test_private_user_is_visible_to_themselves_and_when_privacy_is_not_respected(self) -> None:
        set_current_viewer_username("bob")
        self.assertEqual(FreeIPAUser("bob", _PRIVATE_USER_DATA).email, "bob@example.org")
        set_current_viewer_username("alice")
        self.assertEqual(FreeIPAUser("bob", _PRIVATE_USER_DATA, respect_privacy=False).email, "bob@example.org")

    def test_get_without_viewer_returns_redacted_private_user(self) -> None:
        clear_current_viewer_username()
        with patch("django.core.cache.cache.get", return_value=_PRIVATE_USER_DATA):
            user = FreeIPAUser.get("bob")
        assert user is not None
        self.assertEqual(user.email, "")


class EmptyUsernameNeverReachesFreeIPATests(TestCase):
    def test_get_and_otp_tokens_skip_freeipa_for_an_empty_username(self) -> None:
        client = MagicMock()
        with (
            patch("core.freeipa.user.FreeIPAUser.get_client", return_value=client),
            patch("django.core.cache.cache.get", return_value=None),
        ):
            self.assertIsNone(FreeIPAUser.get(""))
            self.assertIsNone(FreeIPAUser.get("   "))
            self.assertEqual(FreeIPAUser.otp_tokens(""), [])
        self.assertEqual(client.mock_calls, [])
