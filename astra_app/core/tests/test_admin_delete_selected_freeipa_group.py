
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from python_freeipa.exceptions import Denied

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminDeleteSelectedIPAGroupTests(TestCase):
    def test_bulk_delete_denied_shows_error_message(self) -> None:
        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        target_group = FreeIPAGroup("testgroup", {"cn": ["testgroup"], "description": ["d"], "member": []})

        with (
            patch_freeipa_users(admin_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[target_group]),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=target_group),
            patch.object(target_group, "delete", side_effect=Denied("Insufficient access", 0)),
        ):
            url = reverse("admin:core_ipagroup_changelist")
            confirm = self.client.post(
                url,
                data={
                    "action": "delete_selected",
                    "_selected_action": ["testgroup"],
                },
                follow=False,
            )

            self.assertEqual(confirm.status_code, 200)
            self.assertContains(confirm, "Are you sure", status_code=200)

            resp = self.client.post(
                url,
                data={
                    "action": "delete_selected",
                    "_selected_action": ["testgroup"],
                    "post": "yes",
                },
                follow=True,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Failed to delete")
        self.assertContains(resp, "Insufficient access")

    def test_delete_view_denied_shows_error_message(self) -> None:
        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        target_group = FreeIPAGroup("testgroup", {"cn": ["testgroup"], "description": ["d"], "member": []})

        with (
            patch_freeipa_users(admin_user),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=target_group),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[target_group]),
            patch.object(target_group, "delete", side_effect=Denied("Insufficient access", 0)),
        ):
            url = reverse("admin:core_ipagroup_delete", args=["testgroup"])
            resp = self.client.post(url, data={"post": "yes"}, follow=True)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Insufficient access")
