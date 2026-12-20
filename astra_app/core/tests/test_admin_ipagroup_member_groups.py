
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminIPAGroupMemberGroupsTests(TestCase):
    def test_admin_can_edit_member_groups(self) -> None:
        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        existing_group = FreeIPAGroup(
            "parent",
            {
                "cn": ["parent"],
                "description": [""],
                "member_user": [],
                "member_group": ["child"],
                "membermanager_group": ["sponsor_child"],
                "objectclass": ["fasgroup"],
            },
        )

        all_users = [admin_user]
        all_groups = [
            FreeIPAGroup("parent", {"cn": ["parent"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("child", {"cn": ["child"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("alpha", {"cn": ["alpha"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("sponsor_child", {"cn": ["sponsor_child"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("sponsor_alpha", {"cn": ["sponsor_alpha"], "objectclass": ["fasgroup"]}),
        ]

        with (
            patch_freeipa_users(admin_user),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=all_users),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=all_groups),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=existing_group),
            patch.object(existing_group, "save"),
            patch.object(existing_group, "add_member_group") as add_member_group,
            patch.object(existing_group, "remove_member_group") as remove_member_group,
            patch.object(existing_group, "add_sponsor_group") as add_sponsor_group,
            patch.object(existing_group, "remove_sponsor_group") as remove_sponsor_group,
        ):
            url = reverse("admin:core_ipagroup_change", args=["parent"])

            # Baseline: the change form should expose a member_groups field.
            resp_form = self.client.get(url)
            self.assertEqual(resp_form.status_code, 200)
            self.assertContains(resp_form, "member_groups")
            self.assertContains(resp_form, "sponsor_groups")

            resp = self.client.post(
                url,
                data={
                    "cn": "parent",
                    "description": "",
                    "members": [],
                    "sponsors": [],
                    "member_groups": ["alpha"],
                    "sponsor_groups": ["sponsor_alpha"],
                    "fas_url": "",
                    "fas_mailing_list": "",
                    "fas_irc_channels": "",
                    "fas_discussion_url": "",
                    "fas_group": True,
                    "_save": "Save",
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 302)
        add_member_group.assert_called_once_with("alpha")
        remove_member_group.assert_called_once_with("child")
        add_sponsor_group.assert_called_once_with("sponsor_alpha")
        remove_sponsor_group.assert_called_once_with("sponsor_child")

    def test_admin_change_form_uses_team_leads_language(self) -> None:
        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        existing_group = FreeIPAGroup(
            "parent",
            {
                "cn": ["parent"],
                "description": [""],
                "member_user": [],
                "member_group": [],
                "membermanager_user": ["alice"],
                "membermanager_group": ["team-leads"],
                "objectclass": ["fasgroup"],
            },
        )

        all_users = [admin_user]
        all_groups = [
            FreeIPAGroup("parent", {"cn": ["parent"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("team-leads", {"cn": ["team-leads"], "objectclass": ["fasgroup"]}),
        ]

        with (
            patch_freeipa_users(admin_user),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=all_users),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=all_groups),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=existing_group),
        ):
            resp = self.client.get(reverse("admin:core_ipagroup_change", args=["parent"]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Team leads")
        self.assertContains(resp, "Team lead groups")
        self.assertContains(resp, "Select the users that should be team leads (memberManager) of this group.")
        self.assertContains(resp, "Select the groups that should be team leads (memberManager) of this group.")
