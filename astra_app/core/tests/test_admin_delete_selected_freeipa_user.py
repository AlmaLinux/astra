
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminDeleteSelectedIPAUserTests(TestCase):
    def test_bulk_delete_action_shows_confirmation(self) -> None:
        """Bulk-delete should render Django's confirmation page."""

        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        target_user = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "sn": ["Example"],
                "mail": ["bob@example.org"],
                "memberof_group": [],
            },
        )

        with (
            patch_freeipa_users(admin_user, target_user),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[target_user]),
            patch.object(target_user, "delete", return_value=None),
        ):
            url = reverse("admin:auth_ipauser_changelist")
            resp = self.client.post(
                url,
                data={
                    "action": "delete_selected",
                    "_selected_action": ["bob"],
                    "select_across": "1",
                    "index": "0",
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Are you sure", status_code=200)
