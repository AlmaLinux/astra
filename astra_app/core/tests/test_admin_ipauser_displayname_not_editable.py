
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminIPAUserDisplayNameNotEditableTests(TestCase):
    def test_change_form_shows_displayname_note_and_staff_readonly(self) -> None:
        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        target_user = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "displayname": ["Bob User"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "mail": ["bob@example.com"],
                "fasstatusnote": ["Prefers asynchronous communication"],
                "memberof_group": ["admins"],
            },
        )

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, target_user]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
        ):
            url = reverse("admin:core_ipauser_change", args=["bob"])
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Display name", html)
        self.assertIn("Bob User", html)
        self.assertIn("Note", html)
        self.assertIn("Prefers asynchronous communication", html)
        self.assertIn("Is staff", html)
        self.assertNotIn('name="displayname"', html)
        self.assertNotIn('name="fasstatusnote"', html)
        self.assertNotIn('name="is_staff"', html)
