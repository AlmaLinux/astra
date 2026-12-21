import json
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant
from core.tests.utils_test_data import login_as_freeipa


def _group(cn: str, *, fas: bool = True, members: list[str] | None = None, sponsors: list[str] | None = None,
           member_groups: list[str] | None = None, sponsor_groups: list[str] | None = None) -> FreeIPAGroup:
    return FreeIPAGroup(
        cn,
        {
            "cn": [cn],
            "member_user": members or [],
            "membermanager_user": sponsors or [],
            "membermanager_group": sponsor_groups or [],
            "member_group": member_groups or [],
            "objectclass": ["fasgroup"] if fas else [],
        },
    )


class TeamLeadNestedGroupActionTests(TestCase):
    """Team Leads may only touch nested groups the UI shows, and may not nest into privilege-bearing groups."""

    def _act(self, action: str, group_name: str, *, groups: dict[str, FreeIPAGroup], admin: bool = False) -> object:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "memberof_group": [settings.FREEIPA_ADMIN_GROUP] if admin else [], "c": ["US"]},
        )
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.views_groups.FreeIPAGroup.get", side_effect=groups.get),
            patch("core.views_groups.required_agreements_for_group", return_value=[]),
        ):
            return self.client.post(
                reverse("api-group-action", args=["infra-team"]),
                data=json.dumps({"action": action, "group_name": group_name}),
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )

    def _groups(self, **parent: object) -> dict[str, FreeIPAGroup]:
        parent_group = _group("infra-team", members=["alice"], sponsors=["alice"], **parent)
        for method in ("add_member_group", "remove_member_group", "remove_sponsor_group"):
            setattr(parent_group, method, MagicMock())
        return {
            "infra-team": parent_group,
            "hidden": _group("hidden", fas=False),
            "child": _group("child", members=["bob"]),
        }

    def test_team_lead_cannot_remove_or_demote_a_group_that_is_not_a_fas_group(self) -> None:
        for action, method in (("remove_member_group", "remove_member_group"), ("demote_sponsor_group", "remove_sponsor_group")):
            with self.subTest(action):
                groups = self._groups(member_groups=["hidden"], sponsor_groups=["hidden"])

                response = self._act(action, "hidden", groups=groups)

                self.assertEqual(response.status_code, 403)
                getattr(groups["infra-team"], method).assert_not_called()

    def test_team_lead_still_removes_a_fas_member_group(self) -> None:
        groups = self._groups(member_groups=["child"])

        response = self._act("remove_member_group", "child", groups=groups)

        self.assertEqual(response.status_code, 200)
        groups["infra-team"].remove_member_group.assert_called_once_with("child")

    def test_team_lead_cannot_nest_a_group_into_a_group_that_carries_permission_grants(self) -> None:
        FreeIPAPermissionGrant.objects.create(
            permission="astra.add_membership",
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            principal_name="infra-team",
        )
        groups = self._groups()

        response = self._act("add_member_group", "child", groups=groups)

        self.assertEqual(response.status_code, 403)
        groups["infra-team"].add_member_group.assert_not_called()

    def test_team_lead_cannot_nest_a_group_into_a_group_inside_a_committee_group(self) -> None:
        parent_group = _group("infra-team", members=["alice"], sponsors=["alice"])
        parent_group._group_data["memberof_group"] = [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]
        parent_group = FreeIPAGroup("infra-team", parent_group._group_data)
        parent_group.add_member_group = MagicMock()
        groups = {"infra-team": parent_group, "child": _group("child", members=["bob"])}

        response = self._act("add_member_group", "child", groups=groups)

        self.assertEqual(response.status_code, 403)
        parent_group.add_member_group.assert_not_called()

    def test_an_admin_can_still_nest_into_a_group_that_carries_permission_grants(self) -> None:
        FreeIPAPermissionGrant.objects.create(
            permission="astra.add_membership",
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            principal_name="infra-team",
        )
        groups = self._groups()

        response = self._act("add_member_group", "child", groups=groups, admin=True)

        self.assertEqual(response.status_code, 200)
        groups["infra-team"].add_member_group.assert_called_once_with("child")
