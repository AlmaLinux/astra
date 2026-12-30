import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from python_freeipa.exceptions import FreeIPAError
from requests.exceptions import ConnectionError as RequestsConnectionError

from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.circuit_breaker import freeipa_breaker
from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import _user_cache_key, _users_list_cache_key
from core.models import FreeIPAPermissionGrant
from core.permissions import ASTRA_ADD_ELECTION, ASTRA_VIEW_MEMBERSHIP
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import (
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)
from core.views_utils import MSG_SERVICE_UNAVAILABLE


class GroupsApiTests(TestCase):
    def _login_alice(self) -> None:
        self.enterContext(patch_freeipa_users(make_freeipa_user("alice")))
        login_as_freeipa(self.client, "alice")

    def _make_group(
        self,
        cn: str,
        *,
        description: str = "",
        members: list[str] | None = None,
        sponsors: list[str] | None = None,
        sponsor_groups: list[str] | None = None,
        member_groups: list[str] | None = None,
    ) -> FreeIPAGroup:
        return FreeIPAGroup(
            cn,
            {
                "cn": [cn],
                "description": [description],
                "member_user": members or [],
                "membermanager_user": sponsors or [],
                "membermanager_group": sponsor_groups or [],
                "member_group": member_groups or [],
                "objectclass": ["fasgroup"],
            },
        )

    def test_groups_api_returns_description_matches_excludes_non_fas_groups_and_preserves_payload_shape(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        alpha = self._make_group("alpha-team", description="Core Ops Team", members=["a", "b"])
        beta = self._make_group("beta-team", description="Beta Team", members=["c"])
        hidden = FreeIPAGroup(
            "ops-shadow",
            {
                "cn": ["ops-shadow"],
                "description": ["Core Ops Shadow"],
                "member_user": ["d"],
                "membermanager_user": [],
                "membermanager_group": [],
                "member_group": [],
                "objectclass": [],
            },
        )
        alpha.member_count_recursive = MagicMock(return_value=2)
        beta.member_count_recursive = MagicMock(return_value=1)
        hidden.member_count_recursive = MagicMock(return_value=7)

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch("core.views_groups.FreeIPAGroup.all", return_value=[alpha, beta, hidden]):
                response = self.client.get(
                    reverse("api-groups"),
                    {"q": "OPS", "page": "1"},
                    HTTP_ACCEPT="application/json",
                )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["q"], "OPS")
        self.assertEqual([item["cn"] for item in payload["items"]], ["alpha-team"])
        self.assertEqual(payload["items"][0]["member_count"], 2)
        self.assertNotIn("detail_url", payload["items"][0])
        self.assertEqual(payload["pagination"]["page"], 1)
        hidden.member_count_recursive.assert_not_called()

    def test_groups_api_sorts_items_by_lowercase_group_name(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        zulu = self._make_group("Zulu", description="Zulu Team", members=["z"])
        alpha = self._make_group("alpha", description="Alpha Team", members=["a"])
        beta = self._make_group("Beta", description="Beta Team", members=["b"])
        zulu.member_count_recursive = MagicMock(return_value=1)
        alpha.member_count_recursive = MagicMock(return_value=1)
        beta.member_count_recursive = MagicMock(return_value=1)

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch("core.views_groups.FreeIPAGroup.all", return_value=[zulu, alpha, beta]):
                response = self.client.get(
                    reverse("api-groups"),
                    {"page": "1"},
                    HTTP_ACCEPT="application/json",
                )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual([item["cn"] for item in payload["items"]], ["alpha", "Beta", "Zulu"])
        self.assertEqual(payload["pagination"]["page"], 1)

    def test_group_info_api_returns_group_info_without_paging(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        group = self._make_group(
            "infra-team",
            description="Infra Team",
            members=["alice", "bob"],
            sponsors=["alice"],
            sponsor_groups=["sponsor-subgroup"],
        )
        sponsor_subgroup = self._make_group("sponsor-subgroup", description="Subgroup")
        group.member_count_recursive = MagicMock(return_value=2)

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch("core.views_groups.FreeIPAGroup.get", side_effect=lambda cn: group if cn == "infra-team" else sponsor_subgroup):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    response = self.client.get(
                        reverse("api-group-detail-info", args=["infra-team"]),
                        HTTP_ACCEPT="application/json",
                    )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["group"]["cn"], "infra-team")
        self.assertTrue(payload["group"]["is_member"])
        self.assertTrue(payload["group"]["is_sponsor"])
        self.assertNotIn("members", payload["group"])
        self.assertNotIn("leaders", payload["group"])
        self.assertNotIn("sponsor_groups", payload["group"])
        self.assertEqual(payload["group"]["required_agreements"], [])
        self.assertEqual(payload["group"]["unsigned_usernames"], [])
        self.assertNotIn("edit_url", payload["group"])

    def test_group_info_api_omits_agreement_page_urls_from_required_agreements(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        group = self._make_group(
            "infra-team",
            description="Infra Team",
            members=["alice", "bob"],
            sponsors=["alice"],
        )
        group.member_count_recursive = MagicMock(return_value=2)

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch("core.views_groups.FreeIPAGroup.get", return_value=group):
                with patch("core.views_groups.required_agreements_for_group", return_value=["almalinux-coc"]):
                    with patch(
                        "core.views_groups.FreeIPAFASAgreement.get",
                        return_value=SimpleNamespace(users=["alice"]),
                    ):
                        response = self.client.get(
                            reverse("api-group-detail-info", args=["infra-team"]),
                            HTTP_ACCEPT="application/json",
                        )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["group"]["required_agreements"], [{"cn": "almalinux-coc", "signed": True}])
        self.assertEqual(payload["group"]["unsigned_usernames"], ["bob"])

    def _unsigned_usernames_seen_by(self, *, viewer_groups: list[str], sponsors: list[str]) -> list[str]:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": viewer_groups, "c": ["US"]})
        group = self._make_group("infra-team", members=["alice", "bob"], sponsors=sponsors)
        group.member_count_recursive = MagicMock(return_value=2)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.views_groups.FreeIPAGroup.get", return_value=group),
            patch("core.views_groups.required_agreements_for_group", return_value=["almalinux-coc"]),
            patch("core.views_groups.FreeIPAFASAgreement.get", return_value=SimpleNamespace(users=["alice"])),
        ):
            response = self.client.get(reverse("api-group-detail-info", args=["infra-team"]))

        self.assertEqual(response.status_code, 200)
        return response.json()["group"]["unsigned_usernames"]

    def test_group_info_api_names_three_leads_to_write_to_other_than_the_viewer(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
        group = self._make_group("infra-team", sponsors=["erin", "alice", "Carol", "dan", "bob"])
        group.member_count_recursive = MagicMock(return_value=0)

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.views_groups.FreeIPAGroup.get", return_value=group),
            patch("core.views_groups.required_agreements_for_group", return_value=[]),
        ):
            response = self.client.get(reverse("api-group-detail-info", args=["infra-team"]))

        self.assertEqual(response.json()["group"]["lead_usernames"], ["bob", "Carol", "dan"])

    def test_group_info_api_hides_unsigned_members_from_plain_members(self) -> None:
        self.assertEqual(self._unsigned_usernames_seen_by(viewer_groups=[], sponsors=[]), [])

    def test_group_info_api_shows_unsigned_members_to_sponsors(self) -> None:
        self.assertEqual(self._unsigned_usernames_seen_by(viewer_groups=[], sponsors=["alice"]), ["bob"])

    def test_group_info_api_shows_unsigned_members_to_the_membership_committee(self) -> None:
        grant_permission("committee", ASTRA_VIEW_MEMBERSHIP, principal_type=FreeIPAPermissionGrant.PrincipalType.group)

        self.assertEqual(self._unsigned_usernames_seen_by(viewer_groups=["committee"], sponsors=[]), ["bob"])

    def test_group_detail_page_renders_route_templates_for_vue_shell(self) -> None:
        self._login_alice()
        group = self._make_group("infra-team", description="Infra Team")

        with patch("core.views_groups.FreeIPAGroup.get", return_value=group):
            response = self.client.get(reverse("group-detail", args=["infra-team"]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-group-detail-edit-url-template="/group/__group_name__/edit/"')
        self.assertContains(response, 'data-group-detail-user-search-api-url="/api/v1/groups/member-users/search"')
        self.assertContains(response, 'data-group-detail-group-search-api-url="/api/v1/groups/member-groups/search"')
        self.assertContains(response, 'data-group-detail-agreement-detail-url-template="/settings/?tab=agreements&amp;agreement=__agreement_cn__"')
        self.assertContains(response, 'data-group-detail-agreements-list-url="/settings/?tab=agreements"')

    def test_group_member_user_search_returns_users_for_logged_in_team_lead(self) -> None:
        self._login_alice()

        group = self._make_group("infra-team", sponsors=["alice"])

        with patch("core.views_groups.FreeIPAGroup.all", return_value=[group]):
            with patch(
                "core.views_groups.search_freeipa_users",
                return_value=[SimpleNamespace(username="bob", full_name="Bob Example")],
            ):
                response = self.client.get(
                    reverse("api-group-member-users-search"),
                    {"q": "bob"},
                    HTTP_ACCEPT="application/json",
                )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["users"], [{"username": "bob", "full_name": "Bob Example"}])

    def test_group_member_user_search_rejects_logged_in_non_team_lead_without_election_permission(self) -> None:
        self._login_alice()

        alpha = self._make_group("child-alpha", description="Alpha Child")
        beta = self._make_group("child-beta", description="Beta Child", sponsors=["carol"])

        with patch("core.views_groups.FreeIPAGroup.all", return_value=[beta, alpha]):
            response = self.client.get(
                reverse("api-group-member-users-search"),
                {"q": "bob"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 403)
        payload = json.loads(response.content)
        self.assertEqual(payload["error"], "Permission denied.")

    def test_group_member_group_search_returns_only_fas_groups_for_logged_in_team_lead(self) -> None:
        self._login_alice()

        alpha = self._make_group("child-alpha", description="Alpha Child")
        beta = self._make_group("child-beta", description="Beta Child", sponsors=["alice"])
        hidden = FreeIPAGroup(
            "hidden-non-fas",
            {
                "cn": ["hidden-non-fas"],
                "description": ["Hidden Child"],
                "member_user": [],
                "membermanager_user": [],
                "membermanager_group": [],
                "member_group": [],
                "objectclass": [],
            },
        )

        with patch("core.views_groups.FreeIPAGroup.all", return_value=[beta, hidden, alpha]):
            response = self.client.get(
                reverse("api-group-member-groups-search"),
                {"q": "child"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(
            payload["groups"],
            [
                {"cn": "child-alpha", "description": "Alpha Child"},
                {"cn": "child-beta", "description": "Beta Child"},
            ],
        )

    def test_group_member_group_search_returns_alphabetically_first_groups_when_truncating(self) -> None:
        self._login_alice()
        groups = [self._make_group(f"child-{i:02d}", sponsors=["alice"]) for i in reversed(range(25))]

        with patch("core.views_groups.FreeIPAGroup.all", return_value=groups):
            response = self.client.get(reverse("api-group-member-groups-search"), {"q": "child"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual([group["cn"] for group in response.json()["groups"]], [f"child-{i:02d}" for i in range(20)])

    def test_group_member_group_search_allows_election_manager_without_team_lead_membership(self) -> None:
        self._login_alice()
        grant_permission("alice", ASTRA_ADD_ELECTION)

        alpha = self._make_group("child-alpha", description="Alpha Child")

        with patch("core.views_groups.FreeIPAGroup.all", return_value=[alpha]):
            response = self.client.get(
                reverse("api-group-member-groups-search"),
                {"q": "child"},
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["groups"], [{"cn": "child-alpha", "description": "Alpha Child"}])

    def test_group_leaders_api_returns_paginated_mixed_leader_items(self) -> None:
        login_as_freeipa(self.client, "alice")
        sponsor_user = FreeIPAUser("alice", {"uid": ["alice"], "cn": ["Alice Example"], "memberof_group": [], "c": ["US"]})

        group = self._make_group(
            "infra-team",
            description="Infra Team",
            members=["alice", "bob"],
            sponsors=["alice"],
            sponsor_groups=["sponsor-subgroup"],
        )
        sponsor_subgroup = self._make_group("sponsor-subgroup", description="Subgroup")

        with patch_freeipa_users(sponsor_user):
            with patch("core.views_groups.FreeIPAGroup.get", side_effect=lambda cn: group if cn == "infra-team" else sponsor_subgroup):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    with patch("core.user_helpers.resolve_avatar_urls_for_users", return_value=({"alice": "/avatars/alice.png"}, 1, 0)):
                        response = self.client.get(
                            reverse("api-group-detail-leaders", args=["infra-team"]),
                            {"page": "1"},
                            HTTP_ACCEPT="application/json",
                        )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["leaders"]["pagination"]["page"], 1)
        self.assertEqual(payload["leaders"]["pagination"]["count"], 2)
        self.assertEqual(payload["leaders"]["items"][0]["kind"], "group")
        self.assertEqual(payload["leaders"]["items"][0]["cn"], "sponsor-subgroup")

        self.assertEqual(payload["leaders"]["items"][1]["kind"], "user")
        self.assertEqual(payload["leaders"]["items"][1]["username"], "alice")
        self.assertEqual(payload["leaders"]["items"][1]["full_name"], "Alice Example")
        self.assertEqual(payload["leaders"]["items"][1]["avatar_url"], "/avatars/alice.png")

    def test_group_members_api_returns_paginated_member_items(self) -> None:
        login_as_freeipa(self.client, "alice")
        sponsor_user = FreeIPAUser("alice", {"uid": ["alice"], "cn": ["Alice Example"], "memberof_group": [], "c": ["US"]})
        member_user = FreeIPAUser("bob", {"uid": ["bob"], "cn": ["Bob Example"], "memberof_group": [], "c": ["US"]})

        group = self._make_group(
            "infra-team",
            description="Infra Team",
            members=["alice", "bob"],
            sponsors=["alice"],
            sponsor_groups=["sponsor-subgroup"],
        )
        sponsor_subgroup = self._make_group("sponsor-subgroup", description="Subgroup")
        group.member_count_recursive = MagicMock(return_value=2)

        with patch_freeipa_users(sponsor_user, member_user):
            with patch("core.views_groups.FreeIPAGroup.get", side_effect=lambda cn: group if cn == "infra-team" else sponsor_subgroup):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    with patch("core.user_helpers.resolve_avatar_urls_for_users", return_value=({"alice": "/avatars/alice.png", "bob": "/avatars/bob.png"}, 2, 0)):
                        response = self.client.get(
                            reverse("api-group-detail-members", args=["infra-team"]),
                            {"q": "bo", "page": "1"},
                            HTTP_ACCEPT="application/json",
                        )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["members"]["q"], "bo")
        self.assertEqual([item["username"] for item in payload["members"]["items"]], ["bob"])
        self.assertEqual(payload["members"]["items"][0]["full_name"], "Bob Example")
        self.assertEqual(payload["members"]["items"][0]["avatar_url"], "/avatars/bob.png")
        self.assertEqual(payload["members"]["pagination"]["page"], 1)

    def test_group_members_page_of_cached_users_makes_no_freeipa_call_and_never_reads_the_directory_list(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)
        usernames = ["alice", *(f"user{index:02d}" for index in range(30))]
        for username in usernames:
            cache.set(
                _user_cache_key(username),
                {"uid": [username], "cn": [f"{username} Example"], "memberof_group": [], "c": ["US"]},
            )
        # Otherwise the session middleware drops the viewer's row and re-reads it once.
        cache.set("astra:session-freshness:alice", True, timeout=3600)
        group = self._make_group("infra-team", members=usernames)
        group.member_count_recursive = MagicMock(return_value=len(usernames))
        login_as_freeipa(self.client, "alice")
        ipa_client = MagicMock()

        with (
            patch("core.freeipa.user.FreeIPAUser.get_client", return_value=ipa_client),
            patch("core.views_groups.FreeIPAGroup.get", return_value=group),
            patch("core.views_groups.required_agreements_for_group", return_value=[]),
            patch("core.user_helpers.resolve_avatar_urls_for_users", return_value=({}, 0, 0)),
            patch.object(cache, "get", wraps=cache.get) as cache_get,
        ):
            response = self.client.get(
                reverse("api-group-detail-members", args=["infra-team"]), HTTP_ACCEPT="application/json"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(json.loads(response.content)["members"]["items"]), 30)
        self.assertEqual(ipa_client.method_calls, [])
        self.assertNotIn(_users_list_cache_key(), [call.args[0] for call in cache_get.call_args_list])

    def test_group_members_page_does_not_dump_the_directory_when_users_are_not_cached(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)
        group = self._make_group("infra-team", members=["alice", "bob"])
        group.member_count_recursive = MagicMock(return_value=2)
        login_as_freeipa(self.client, "alice")
        rows = {name: {"uid": [name], "cn": [name], "memberof_group": []} for name in ("alice", "bob")}
        ipa_client = MagicMock()
        ipa_client.user_show.side_effect = lambda username, **_kwargs: {"result": rows[username]}

        with (
            patch("core.freeipa.user.FreeIPAUser.get_client", return_value=ipa_client),
            patch("core.views_groups.FreeIPAGroup.get", return_value=group),
            patch("core.views_groups.required_agreements_for_group", return_value=[]),
            patch("core.user_helpers.resolve_avatar_urls_for_users", return_value=({}, 0, 0)),
        ):
            response = self.client.get(
                reverse("api-group-detail-members", args=["infra-team"]), HTTP_ACCEPT="application/json"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(ipa_client.user_find.call_count, 0)

    def test_group_members_api_includes_member_groups(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        group = self._make_group(
            "infra-team",
            description="Infra Team",
            members=["alice", "bob"],
            sponsors=["alice"],
        )
        group.member_groups = ["child-zulu", "child-alpha"]
        group.member_count_recursive = MagicMock(return_value=2)

        with patch_freeipa_users(viewer, make_freeipa_user("bob")):
            with patch("core.views_groups.FreeIPAGroup.get", return_value=group):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    with patch(
                        "core.user_helpers.resolve_avatar_urls_for_users",
                        return_value=({"alice": "/avatars/alice.png", "bob": "/avatars/bob.png"}, 2, 0),
                    ):
                        response = self.client.get(
                            reverse("api-group-detail-members", args=["infra-team"]),
                            HTTP_ACCEPT="application/json",
                        )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual([item["cn"] for item in payload["member_groups"]["items"]], ["child-alpha", "child-zulu"])

    def test_group_members_api_excludes_non_fas_member_groups(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        group = self._make_group(
            "infra-team",
            description="Infra Team",
            members=["alice", "bob"],
            sponsors=["alice"],
        )
        group.member_groups = ["child-visible", "child-hidden"]
        group.member_count_recursive = MagicMock(return_value=2)
        visible_child = self._make_group("child-visible", description="Visible Child")
        hidden_child = FreeIPAGroup(
            "child-hidden",
            {
                "cn": ["child-hidden"],
                "description": ["Hidden Child"],
                "member_user": [],
                "membermanager_user": [],
                "membermanager_group": [],
                "member_group": [],
                "objectclass": [],
            },
        )

        def get_group(cn: str) -> FreeIPAGroup | None:
            if cn == "infra-team":
                return group
            if cn == "child-visible":
                return visible_child
            if cn == "child-hidden":
                return hidden_child
            return None

        with patch_freeipa_users(viewer, make_freeipa_user("bob")):
            with patch("core.views_groups.FreeIPAGroup.get", side_effect=get_group):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    with patch(
                        "core.user_helpers.resolve_avatar_urls_for_users",
                        return_value=({"alice": "/avatars/alice.png", "bob": "/avatars/bob.png"}, 2, 0),
                    ):
                        response = self.client.get(
                            reverse("api-group-detail-members", args=["infra-team"]),
                            HTTP_ACCEPT="application/json",
                        )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual([item["cn"] for item in payload["member_groups"]["items"]], ["child-visible"])

    def test_group_action_api_requires_team_lead_for_member_management(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        group = self._make_group("infra-team", members=["alice"], sponsors=[])

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch("core.views_groups.FreeIPAGroup.get", return_value=group):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    response = self.client.post(
                        reverse("api-group-action", args=["infra-team"]),
                        data=json.dumps({"action": "remove_member", "username": "bob"}),
                        content_type="application/json",
                        HTTP_ACCEPT="application/json",
                    )

        self.assertEqual(response.status_code, 403)
        payload = json.loads(response.content)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "Only Team Leads can manage group members.")

    def test_group_action_api_refuses_nesting_a_group_that_is_not_allowed(self) -> None:
        non_fas = FreeIPAGroup("child-team", {"cn": ["child-team"], "member_user": ["bob"], "objectclass": []})
        with_lead = self._make_group("child-team", members=["alice"])
        nested_lead = self._make_group("child-team", members=["bob"], member_groups=["grandchild"])
        grandchild = self._make_group("grandchild", members=["alice"])
        plain = self._make_group("child-team", members=["bob"])
        # (case, group_name posted, child group FreeIPA knows, parent's gating agreements, expected error)
        cases = (
            ("non-FAS child", "child-team", non_fas, [], "FAS group"),
            ("unknown child", "child-team", None, [], "FAS group"),
            ("group into itself", "infra-team", None, [], "itself"),
            ("child containing the Team Lead", "child-team", with_lead, [], "yourself"),
            ("child nesting a group containing the Team Lead", "child-team", nested_lead, [], "yourself"),
            ("parent with required agreements", "child-team", plain, ["coc"], "agreement"),
        )
        for name, group_name, child, agreements, expected in cases:
            with self.subTest(case=name):
                login_as_freeipa(self.client, "alice")
                viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
                group = self._make_group("infra-team", members=["alice"], sponsors=["alice"])
                group.add_member_group = MagicMock()
                groups = {"infra-team": group, "child-team": child, "grandchild": grandchild}
                with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
                    with patch("core.views_groups.FreeIPAGroup.get", side_effect=groups.get):
                        with patch("core.views_groups.required_agreements_for_group", return_value=agreements):
                            response = self.client.post(
                                reverse("api-group-action", args=["infra-team"]),
                                data=json.dumps({"action": "add_member_group", "group_name": group_name}),
                                content_type="application/json",
                                HTTP_ACCEPT="application/json",
                            )

                self.assertEqual(response.status_code, 400)
                self.assertIn(expected, response.json()["error"])
                group.add_member_group.assert_not_called()

    def _team_lead_adds_member_to_nested_group(self, *, signed: list[str]) -> tuple[object, MagicMock]:
        """Alice leads "child-team", nested in "parent-team", whose agreement `signed` users have signed."""
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
        child = self._make_group("child-team", members=["alice"], sponsors=["alice"])
        child._group_data["memberof_group"] = ["parent-team"]
        child = FreeIPAGroup("child-team", child._group_data)
        child.add_member = MagicMock()
        agreement = FreeIPAFASAgreement(
            "coc", {"cn": ["coc"], "ipaenabledflag": ["TRUE"], "member_group": ["parent-team"], "memberuser_user": signed}
        )
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.views_groups.FreeIPAGroup.get", return_value=child),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[agreement]),
        ):
            response = self.client.post(
                reverse("api-group-action", args=["child-team"]),
                data=json.dumps({"action": "add_member", "username": "bob"}),
                content_type="application/json",
                HTTP_ACCEPT="application/json",
            )
        return response, child.add_member

    def test_group_action_api_refuses_a_member_who_has_not_signed_a_parent_groups_agreement(self) -> None:
        response, add_member = self._team_lead_adds_member_to_nested_group(signed=[])

        self.assertEqual(response.status_code, 400)
        self.assertIn("coc", response.json()["error"])
        add_member.assert_not_called()

    def test_group_action_api_adds_a_member_who_signed_a_parent_groups_agreement(self) -> None:
        response, add_member = self._team_lead_adds_member_to_nested_group(signed=["bob"])

        self.assertEqual(response.status_code, 200)
        add_member.assert_called_once_with("bob")

    def test_group_action_api_allows_team_lead_to_add_and_remove_member_groups(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        group = self._make_group("infra-team", members=["alice"], sponsors=["alice"])
        group.add_member_group = MagicMock()
        group.remove_member_group = MagicMock()
        child = self._make_group("child-team", members=["bob"])
        groups = {"infra-team": group, "child-team": child}

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch("core.views_groups.FreeIPAGroup.get", side_effect=lambda cn: groups.get(cn)):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    add_response = self.client.post(
                        reverse("api-group-action", args=["infra-team"]),
                        data=json.dumps({"action": "add_member_group", "group_name": "child-team"}),
                        content_type="application/json",
                        HTTP_ACCEPT="application/json",
                    )
                    remove_response = self.client.post(
                        reverse("api-group-action", args=["infra-team"]),
                        data=json.dumps({"action": "remove_member_group", "group_name": "child-team"}),
                        content_type="application/json",
                        HTTP_ACCEPT="application/json",
                    )

        self.assertEqual(add_response.status_code, 200)
        self.assertTrue(add_response.json()["ok"])
        group.add_member_group.assert_called_once_with("child-team")

        self.assertEqual(remove_response.status_code, 200)
        self.assertTrue(remove_response.json()["ok"])
        group.remove_member_group.assert_called_once_with("child-team")

    def test_group_action_api_maps_member_group_operation_failure_to_400(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        group = self._make_group("infra-team", members=["alice"], sponsors=["alice"])
        group.remove_member_group = MagicMock(side_effect=FreeIPAOperationFailed("Cannot remove child-team."))

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch("core.views_groups.FreeIPAGroup.get", return_value=group):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    response = self.client.post(
                        reverse("api-group-action", args=["infra-team"]),
                        data=json.dumps({"action": "remove_member_group", "group_name": "child-team"}),
                        content_type="application/json",
                        HTTP_ACCEPT="application/json",
                    )

        self.assertEqual(response.status_code, 400)
        payload = json.loads(response.content)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "Cannot remove child-team.")

    def test_group_action_api_allows_team_lead_to_manage_group_team_leads(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        promote_group = self._make_group(
            "infra-team",
            members=["alice"],
            sponsors=["alice"],
        )
        promote_group.member_groups = ["child-team"]
        promote_group.sponsor_groups = []
        promote_group.add_sponsor_group = MagicMock()

        demote_group = self._make_group(
            "infra-team",
            members=["alice"],
            sponsors=["alice"],
            sponsor_groups=["child-team"],
        )
        demote_group.member_groups = ["child-team"]
        demote_group.remove_sponsor_group = MagicMock()

        child_group = self._make_group("child-team", description="Child Team")
        current_group = promote_group

        def get_group(cn: str) -> FreeIPAGroup | None:
            if cn == "infra-team":
                return current_group
            if cn == "child-team":
                return child_group
            return None

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch("core.views_groups.FreeIPAGroup.get", side_effect=get_group):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    promote_response = self.client.post(
                        reverse("api-group-action", args=["infra-team"]),
                        data=json.dumps({"action": "promote_member_group", "group_name": "child-team"}),
                        content_type="application/json",
                        HTTP_ACCEPT="application/json",
                    )

                    current_group = demote_group
                    demote_response = self.client.post(
                        reverse("api-group-action", args=["infra-team"]),
                        data=json.dumps({"action": "demote_sponsor_group", "group_name": "child-team"}),
                        content_type="application/json",
                        HTTP_ACCEPT="application/json",
                    )

        self.assertEqual(promote_response.status_code, 200)
        self.assertTrue(promote_response.json()["ok"])
        promote_group.add_sponsor_group.assert_called_once_with("child-team")

        self.assertEqual(demote_response.status_code, 200)
        self.assertTrue(demote_response.json()["ok"])
        demote_group.remove_sponsor_group.assert_called_once_with("child-team")

    def test_group_action_api_lowercases_mixed_case_group_path(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
        viewer.remove_from_group = MagicMock()

        group = self._make_group("infra-team", members=["alice"])

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            with patch(
                "core.views_groups.FreeIPAGroup.get",
                side_effect=lambda cn: group if cn == "infra-team" else None,
            ):
                with patch("core.views_groups.required_agreements_for_group", return_value=[]):
                    response = self.client.post(
                        reverse("api-group-action", args=["INFRA-Team"]),
                        data=json.dumps({"action": "leave"}),
                        content_type="application/json",
                    )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        viewer.remove_from_group.assert_called_once_with("infra-team")


class GroupActionFreeIPATests(TestCase):
    """The group write APIs against a fake FreeIPA client, so the real wrappers run."""

    def setUp(self) -> None:
        context = fake_freeipa_client()
        self.freeipa = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        for username in ("alice", "bob", "carol", "dave"):
            self.freeipa.add_user(username)
        self.freeipa.add_group(
            "infra-team",
            members=["alice", "bob", "carol"],
            sponsors=["alice", "carol"],
            member_groups=["child-team", "lead-team"],
            sponsor_groups=["lead-team"],
            objectclass=["fasgroup"],
        )
        for cn in ("child-team", "lead-team", "other-team"):
            self.freeipa.add_group(cn, objectclass=["fasgroup"])
        login_as_freeipa(self.client, "alice")

    def _act(self, group: str, **payload: str):
        return self.client.post(
            reverse("api-group-action", args=[group]),
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_refuses_changes_that_make_no_sense_and_sends_nothing(self) -> None:
        for group, payload, status, error in (
            ("other-team", {"action": "leave"}, 400, "You are not a member of this group."),
            ("other-team", {"action": "stop_sponsoring"}, 403, "You are not a Team Lead of this group."),
            ("infra-team", {"action": "frobnicate"}, 400, "Invalid action."),
            ("infra-team", {"action": "add_member"}, 400, "Please provide a username."),
            ("infra-team", {"action": "add_member_group"}, 400, "Please provide a group name."),
            ("infra-team", {"action": "add_member", "username": "Alice"}, 400, "add yourself"),
            ("infra-team", {"action": "promote_member", "username": "carol"}, 400, "already a Team Lead"),
            ("infra-team", {"action": "promote_member", "username": "dave"}, 400, "must be a member"),
            ("infra-team", {"action": "demote_sponsor", "username": "alice"}, 400, "Team membership box"),
            ("infra-team", {"action": "demote_sponsor", "username": "bob"}, 400, "User is not a Team Lead"),
            ("infra-team", {"action": "promote_member_group", "group_name": "lead-team"}, 400, "already a Team Lead"),
            ("infra-team", {"action": "promote_member_group", "group_name": "other-team"}, 400, "must be a member"),
            ("infra-team", {"action": "demote_sponsor_group", "group_name": "child-team"}, 400, "not a Team Lead"),
        ):
            with self.subTest(group=group, payload=payload):
                response = self._act(group, **payload)

                self.assertEqual(response.status_code, status, response.content)
                self.assertIn(error, response.json()["error"])
        self.assertEqual(self.freeipa.writes, [])

    def test_adding_and_removing_a_member_changes_the_group_in_freeipa(self) -> None:
        for action, username, members in (
            ("add_member", "dave", ["alice", "bob", "carol", "dave"]),
            ("remove_member", "bob", ["alice", "carol", "dave"]),
        ):
            with self.subTest(action=action):
                response = self._act("infra-team", action=action, username=username)

                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(self.freeipa.groups["infra-team"]["member_user"], members)

    def test_a_member_team_can_be_made_team_lead_and_back(self) -> None:
        for action, group_name, sponsor_groups in (
            ("promote_member_group", "child-team", ["lead-team", "child-team"]),
            ("demote_sponsor_group", "lead-team", ["child-team"]),
        ):
            with self.subTest(action=action):
                response = self._act("infra-team", action=action, group_name=group_name)

                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(self.freeipa.groups["infra-team"]["membermanager_group"], sponsor_groups)

    def test_a_failed_change_is_reported_without_internal_details(self) -> None:
        for failure, status, error in (
            ("Insufficient access", 400, "Insufficient access"),
            (RequestsConnectionError("http://ipa.internal refused"), 503, MSG_SERVICE_UNAVAILABLE),
            (FreeIPAError("secret internal text", 500), 500, "Failed to add member due to an internal error."),
        ):
            with self.subTest(status=status):
                self.freeipa.failures = {("group_add_member", "dave"): failure}

                response = self._act("infra-team", action="add_member", username="dave")

                self.assertEqual(response.status_code, status, response.content)
                self.assertFalse(response.json()["ok"])
                self.assertIn(error, response.json()["error"])
                self.assertNotIn("internal text", response.content.decode())
                self.assertNotIn("ipa.internal", response.content.decode())

    def test_nothing_is_sent_while_the_circuit_breaker_is_open(self) -> None:
        # The group and the viewer are cached, as they are when FreeIPA goes down under a page in use.
        self.assertEqual(self.client.get(reverse("api-group-detail-info", args=["infra-team"])).status_code, 200)
        freeipa_breaker.open()
        self.addCleanup(freeipa_breaker.reset)

        response = self._act("infra-team", action="remove_member", username="bob")

        self.assertEqual(response.status_code, 503, response.content)
        self.assertEqual(self.freeipa.writes, [])

    def test_member_searches_answer_team_leads_only_and_never_list_everyone(self) -> None:
        response = self.client.get(reverse("api-group-member-users-search"), {"q": " "})
        self.assertEqual(response.json(), {"users": []})

        self.freeipa.groups["infra-team"]["membermanager_user"] = ["carol"]
        self.freeipa.groups["infra-team"]["membermanager_group"] = []
        cache.clear()
        response = self.client.get(reverse("api-group-member-groups-search"), {"q": "team"})

        self.assertEqual(response.status_code, 403)
        self.assertNotIn("child-team", response.content.decode())

    def test_a_blank_group_name_is_not_found_without_asking_freeipa(self) -> None:
        self.freeipa.failures = {("group_find", "*"): AssertionError("FreeIPA was asked for a blank name")}

        response = self.client.get(reverse("api-group-detail-info", args=[" "]))

        self.assertEqual(response.status_code, 404)

    def test_group_edit_refuses_an_empty_request(self) -> None:
        response = self.client.put(
            reverse("api-group-edit", args=["infra-team"]), data="{}", content_type="application/json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.freeipa.writes, [])
