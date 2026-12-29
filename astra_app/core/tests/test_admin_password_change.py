from django.test import TestCase
from django.urls import reverse

from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users
from core.views_utils import settings_url


class AdminPasswordChangeTests(TestCase):
    """Passwords live in FreeIPA, so the admin's "Change password" leads to Settings, Security."""

    def test_admin_is_sent_to_the_security_settings_instead_of_djangos_form(self) -> None:
        login_as_freeipa(self.client, "alice")
        url = reverse("admin:password_change")

        with patch_freeipa_users(make_freeipa_user("alice", groups=["admins"])):
            for response in (
                self.client.get(url),
                self.client.post(url, {"old_password": "a", "new_password1": "b", "new_password2": "b"}),
            ):
                self.assertRedirects(response, settings_url(tab="security"), fetch_redirect_response=False)

    def test_others_are_still_turned_away_by_the_admin(self) -> None:
        login_as_freeipa(self.client, "bob")

        with patch_freeipa_users(make_freeipa_user("bob")):
            response = self.client.get(reverse("admin:password_change"))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(reverse("admin:login")))
