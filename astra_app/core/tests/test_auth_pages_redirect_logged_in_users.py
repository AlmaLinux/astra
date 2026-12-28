
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AuthPagesRedirectLoggedInUsersTests(TestCase):
    def _make_freeipa_user(self, username: str) -> FreeIPAUser:
        return FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": [f"{username}@example.com"],
            },
        )

    @override_settings(DEFAULT_FROM_EMAIL="Astra Support <support-test@example.com>")
    def test_login_redirects_logged_in_user_to_profile(self) -> None:
        client = Client()
        login_as_freeipa(client, "alice")
        freeipa_user = self._make_freeipa_user("alice")

        with (
            patch_freeipa_users(freeipa_user),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
        ):
            resp = client.get("/login/", follow=True)

        profile_url = reverse("user-profile", kwargs={"username": "alice"})
        self.assertTrue(resp.redirect_chain)
        self.assertEqual(resp.redirect_chain[-1], (profile_url, 302))
        self.assertContains(resp, "Contact Support")
        self.assertContains(resp, "mailto:support-test@example.com")
        self.assertNotContains(resp, ">Support<", html=False)
        self.assertNotContains(resp, "Report a bug")
