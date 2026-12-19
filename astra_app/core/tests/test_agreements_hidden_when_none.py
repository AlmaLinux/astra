
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AgreementsHiddenWhenNoneTests(TestCase):
    def test_profile_hides_agreement_count_when_no_agreements_exist(self):
        username = "admin"
        login_as_freeipa(self.client, username)

        fu = FreeIPAUser(username, {"uid": [username], "givenname": ["A"], "sn": ["Dmin"], "mail": [""]})

        with patch_freeipa_users(fu):
            with patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]):
                with patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]):
                    resp = self.client.get(reverse("user-profile", args=[username]))

        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(b"Agreement(s)", resp.content)

    def test_settings_tabs_hide_agreements_when_no_agreements_exist(self):
        username = "alice"
        login_as_freeipa(self.client, username)

        middleware_user = FreeIPAUser(username, {"uid": [username], "givenname": ["Alice"], "sn": ["User"]})

        fake_user = SimpleNamespace(
            username=username,
            first_name="Alice",
            last_name="User",
            email="a@example.org",
            is_authenticated=True,
            groups_list=[],
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "fasIsPrivate": ["FALSE"],
            },
        )

        with patch_freeipa_users(middleware_user):
            with patch(
                "core.freeipa.user.FreeIPAUser.get",
                # Only the settings view asks for the unredacted record; the middleware gets the plain user.
                side_effect=lambda _username, *, respect_privacy=True: middleware_user if respect_privacy else fake_user,
            ):
                with patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]):
                    resp = self.client.get(reverse("settings"))

        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(b"#agreements", resp.content)
        self.assertNotIn(b">Agreements<", resp.content)
        self.assertNotIn(b"'agreements'", resp.content)
