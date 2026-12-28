
import json
from unittest.mock import MagicMock, patch

from django.http import HttpResponse
from django.test import TestCase
from django.urls import reverse

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users


class GroupDetailPromoteMemberToSponsorTests(TestCase):
    def test_group_detail_shows_promote_button_for_sponsor(self) -> None:
        login_as_freeipa(self.client, "sponsor1")

        sponsor = FreeIPAUser("sponsor1", {"uid": ["sponsor1"], "memberof_group": []})
        group = FreeIPAGroup(
            "testgroup",
            {
                "cn": ["testgroup"],
                "description": [""],
                "member_user": ["member1"],
                "member_group": [],
                "membermanager_user": ["sponsor1"],
                "membermanager_group": [],
                "objectclass": ["fasgroup"],
            },
        )

        with (
            patch_freeipa_users(sponsor, make_freeipa_user("member1")),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=group),
        ):
            resp = self.client.get("/group/testgroup/")
            members_resp = self.client.get(reverse("api-group-detail-members", args=["testgroup"]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "data-group-detail-root")
        self.assertContains(resp, reverse("api-group-detail-members", args=["testgroup"]))
        self.assertEqual(members_resp.status_code, 200)
        member_items = members_resp.json()["members"]["items"]
        self.assertTrue(any(item.get("username") == "member1" and not item.get("is_leader") for item in member_items))

    def test_promote_member_matches_a_mixed_case_username(self) -> None:
        # FreeIPA stores usernames lowercased, so a typed "Member1" is the member "member1".
        login_as_freeipa(self.client, "sponsor1")

        sponsor = FreeIPAUser("sponsor1", {"uid": ["sponsor1"], "memberof_group": []})
        group = FreeIPAGroup(
            "testgroup",
            {
                "cn": ["testgroup"],
                "description": [""],
                "member_user": ["member1"],
                "member_group": [],
                "membermanager_user": ["sponsor1"],
                "membermanager_group": [],
                "objectclass": ["fasgroup"],
            },
        )
        group.add_sponsor = MagicMock()

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=sponsor),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=group),
        ):
            resp = self.client.post(
                reverse("api-group-action", args=["testgroup"]),
                data=json.dumps({"action": "promote_member", "username": " Member1 "}),
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200, resp.json())
        group.add_sponsor.assert_called_once_with("member1")

    def test_sponsor_can_demote_other_sponsor(self) -> None:
        login_as_freeipa(self.client, "sponsor1")

        sponsor = FreeIPAUser("sponsor1", {"uid": ["sponsor1"], "memberof_group": []})
        group = FreeIPAGroup(
            "testgroup",
            {
                "cn": ["testgroup"],
                "description": [""],
                "member_user": ["member1"],
                "member_group": [],
                "membermanager_user": ["sponsor1", "sponsor2"],
                "membermanager_group": [],
                "objectclass": ["fasgroup"],
            },
        )
        group.remove_sponsor = MagicMock()

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=sponsor),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=group),
        ):
            resp = self.client.post(
                reverse("api-group-action", args=["testgroup"]),
                data=json.dumps({"action": "demote_sponsor", "username": "sponsor2"}),
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        group.remove_sponsor.assert_called_once_with("sponsor2")

    def _post_team_lead_action(self, payload: dict[str, str], *, client: MagicMock) -> HttpResponse:
        """Run a group action as Team Lead sponsor1, with `client` in place of the FreeIPA connection."""
        login_as_freeipa(self.client, "sponsor1")
        group = FreeIPAGroup(
            "testgroup",
            {
                "cn": ["testgroup"],
                "member_user": ["member1"],
                "membermanager_user": ["sponsor1", "sponsor2"],
                "objectclass": ["fasgroup"],
            },
        )
        with (
            patch_freeipa_users(make_freeipa_user("sponsor1")),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=group),
            patch("core.freeipa.group.FreeIPAGroup.get_client", return_value=client),
        ):
            return self.client.post(
                reverse("api-group-action", args=["testgroup"]),
                data=json.dumps(payload),
                content_type="application/json",
            )

    def test_team_lead_changes_are_sent_to_freeipa(self) -> None:
        for payload, command, username in (
            ({"action": "promote_member", "username": "member1"}, "group_add_member_manager", "member1"),
            ({"action": "demote_sponsor", "username": "sponsor2"}, "group_remove_member_manager", "sponsor2"),
            ({"action": "stop_sponsoring"}, "group_remove_member_manager", "sponsor1"),
        ):
            with self.subTest(action=payload["action"]):
                client = MagicMock()
                # FreeIPA lists every kind of member under "failed", empty when all went well.
                client._request.return_value = {"completed": 1, "failed": {"membermanager": {"user": [], "group": []}}}

                response = self._post_team_lead_action(payload, client=client)

                self.assertEqual(response.status_code, 200, response.content)
                client._request.assert_called_once_with(command, ["testgroup"], {"user": [username]})

    def test_a_team_lead_change_freeipa_refuses_is_reported_as_failed(self) -> None:
        client = MagicMock()
        client._request.return_value = {
            "completed": 0,
            "failed": {"membermanager": {"user": [["member1", "no such entry"]], "group": []}},
        }

        response = self._post_team_lead_action({"action": "promote_member", "username": "member1"}, client=client)

        self.assertEqual(response.status_code, 400)
        self.assertIn("no such entry", response.json()["error"])
