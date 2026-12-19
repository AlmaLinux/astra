
import re
from types import SimpleNamespace
from unittest.mock import patch

from django.test import Client, TestCase

from core.freeipa.client import clear_current_viewer_username, set_current_viewer_username
from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipType, Organization
from core.permissions import ASTRA_VIEW_MEMBERSHIP, ASTRA_VIEW_USER_DIRECTORY
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    login_as_live_freeipa,
    patch_freeipa_users,
)


class _DummyUserFindClient:
    def __init__(self, result: dict[str, object], user_show_result: dict[str, object] | None = None) -> None:
        self.result = result
        self.user_show_result = dict(user_show_result) if isinstance(user_show_result, dict) else None

    def user_find(self, *args: object, **kwargs: object) -> dict[str, object]:
        del args
        del kwargs
        return self.result

    def user_show(self, username: str, *args: object, **kwargs: object) -> dict[str, object]:
        del args
        del kwargs
        if self.user_show_result is not None:
            return {"result": self.user_show_result}
        return {
            "result": {
                "uid": [str(username)],
                "givenname": [str(username).title()],
                "sn": ["User"],
                "mail": [f"{username}@example.org"],
            }
        }


class _BranchingUserFindClient:
    def __init__(self, results_by_criteria: dict[str, dict[str, object]]) -> None:
        self.results_by_criteria = results_by_criteria
        self.calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def user_find(self, *args: object, **kwargs: object) -> dict[str, object]:
        self.calls.append((args, kwargs))
        criteria = str(kwargs.get("a_criteria") or "")
        return self.results_by_criteria.get(criteria, {"result": []})

    def user_show(self, username: str, *args: object, **kwargs: object) -> dict[str, object]:
        del args
        del kwargs
        return {
            "result": {
                "uid": [str(username)],
                "givenname": [str(username).title()],
                "sn": ["User"],
                "mail": [f"{username}@example.org"],
            }
        }


def _create_org_with_active_membership(*, name: str, representative: str) -> Organization:
    """Only claimed organizations with an active membership are listed for non-reviewers."""
    ensure_core_categories()
    gold, _ = MembershipType.objects.update_or_create(
        code="gold",
        defaults={
            "name": "Gold Sponsor Member",
            "group_cn": "almalinux-gold",
            "category_id": "sponsorship",
            "sort_order": 0,
            "enabled": True,
        },
    )
    organization = Organization.objects.create(name=name, representative=representative)
    Membership.objects.create(target_organization=organization, membership_type=gold, expires_at=FAR_FUTURE)
    return organization


class GlobalSearchTests(TestCase):
    def test_search_requires_login(self) -> None:
        resp = self.client.get("/api/v1/search?q=a")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login/", resp.headers.get("Location", ""))

    def test_search_returns_users_and_groups(self) -> None:
        login_as_live_freeipa(self.client, "admin")

        grant_permission("admin", ASTRA_VIEW_USER_DIRECTORY)

        users = [
            SimpleNamespace(username="jim", full_name="Jim Jones"),
            SimpleNamespace(username="jimbo", full_name="Jimbo Jones"),
        ]

        groups = [
            SimpleNamespace(cn="example-jin", description="", fas_group=True),
            SimpleNamespace(cn="gitdocker-example", description="", fas_group=True, members=[], sponsors=[]),
            SimpleNamespace(cn="ipa_only", description="", fas_group=False),
        ]

        with (
            patch("core.views_search.search_freeipa_users", return_value=users),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups),
        ):
            resp = self.client.get("/api/v1/search?q=ji")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        self.assertEqual([u["username"] for u in data["users"]], ["jim", "jimbo"])
        self.assertNotIn("bob", {u["username"] for u in data["users"]})
        self.assertEqual([g["cn"] for g in data["groups"]], ["example-jin"])
        self.assertNotIn("ipa_only", {g["cn"] for g in data["groups"]})

    def test_search_empty_query_returns_empty_results(self) -> None:
        login_as_live_freeipa(self.client, "admin")

        with (
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[SimpleNamespace(username="alice", full_name="")]),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[SimpleNamespace(cn="fas1", description="", fas_group=True)]),
        ):
            resp = self.client.get("/api/v1/search?q=")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"users": [], "groups": []})

    def test_search_without_directory_access_omits_users_payload(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.org"], "memberof_group": []})

        users = [
            SimpleNamespace(username="jim", full_name="Jim Jones"),
        ]
        groups = [
            SimpleNamespace(cn="example-jin", description="", fas_group=True),
        ]

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=users),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups),
        ):
            resp = self.client.get("/api/v1/search?q=ji")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertNotIn("users", data)
        self.assertNotIn("orgs", data)
        self.assertEqual([g["cn"] for g in data["groups"]], ["example-jin"])

    def test_search_returns_orgs_with_directory_access(self) -> None:
        login_as_live_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_VIEW_USER_DIRECTORY)

        Organization.objects.create(name="AlmaLinux Foundation")
        Organization.objects.create(name="Other Corp")

        with (
            patch("core.views_search.search_freeipa_users", return_value=[]),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get("/api/v1/search?q=Alma")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("orgs", data)
        self.assertEqual([o["name"] for o in data["orgs"]], ["AlmaLinux Foundation"])
        self.assertNotIn("Other Corp", {o["name"] for o in data["orgs"]})

    def test_search_lists_only_organizations_the_viewer_may_open(self) -> None:
        Organization.objects.create(name="Zeta Unclaimed")
        Organization.objects.create(name="Zeta Lapsed", representative="lapsed-rep")
        _create_org_with_active_membership(name="Zeta Active", representative="active-rep")
        grant_permission("election-viewer", ASTRA_VIEW_USER_DIRECTORY)
        grant_permission("committee-viewer", ASTRA_VIEW_USER_DIRECTORY)
        grant_permission("committee-viewer", ASTRA_VIEW_MEMBERSHIP)

        def searched_orgs(username: str) -> list[str]:
            client = Client()
            login_as_freeipa(client, username)
            with (
                patch_freeipa_users(FreeIPAUser(username, {"uid": [username], "memberof_group": []})),
                patch("core.views_search.search_freeipa_users", return_value=[]),
                patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            ):
                response = client.get("/api/v1/search?q=Zeta")
            self.assertEqual(response.status_code, 200)
            return [org["name"] for org in response.json()["orgs"]]

        # Hidden organizations would link to pages that 404 for these viewers.
        self.assertEqual(searched_orgs("election-viewer"), ["Zeta Active"])
        self.assertEqual(searched_orgs("committee-viewer"), ["Zeta Active", "Zeta Lapsed", "Zeta Unclaimed"])

    def test_search_matches_groups_and_orgs_by_user_display_name(self) -> None:
        login_as_live_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_VIEW_USER_DIRECTORY)

        Organization.objects.create(name="Unrelated Org", representative="")
        _create_org_with_active_membership(name="Infra Services", representative="alice")

        users = [
            SimpleNamespace(username="alice", full_name="Alice Example"),
        ]
        groups = [
            SimpleNamespace(
                cn="infra-team",
                description="Core infra",
                fas_group=True,
                members=["alice"],
                sponsors=[],
            ),
            SimpleNamespace(
                cn="docs-team",
                description="Documentation",
                fas_group=True,
                members=["bob"],
                sponsors=[],
            ),
        ]

        with (
            patch("core.views_search.search_freeipa_users", return_value=users),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups),
        ):
            resp = self.client.get("/api/v1/search?q=Example")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("alice", {u["username"] for u in data["users"]})
        self.assertEqual([g["cn"] for g in data["groups"]], ["infra-team"])
        self.assertEqual([o["name"] for o in data["orgs"]], ["Infra Services"])

    def test_search_orgs_result_includes_id_and_name(self) -> None:
        login_as_live_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_VIEW_USER_DIRECTORY)

        org = Organization.objects.create(name="AlmaLinux Foundation")

        with (
            patch("core.views_search.search_freeipa_users", return_value=[]),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get("/api/v1/search?q=Alma")

        data = resp.json()
        self.assertEqual(data["orgs"][0]["id"], org.id)
        self.assertEqual(data["orgs"][0]["name"], "AlmaLinux Foundation")

    def test_search_without_directory_access_omits_orgs(self) -> None:
        login_as_freeipa(self.client, "alice")
        viewer = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.org"], "memberof_group": []})

        Organization.objects.create(name="AlmaLinux Foundation")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get("/api/v1/search?q=Alma")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertNotIn("orgs", data)

    def test_search_does_not_match_private_user_by_full_name(self) -> None:
        login_as_live_freeipa(self.client, "admin")

        grant_permission("admin", ASTRA_VIEW_USER_DIRECTORY)

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.org"],
                "fasIsPrivate": ["FALSE"],
            },
        )
        set_current_viewer_username("admin")
        try:
            FreeIPAUser(
                "bob",
                {
                    "uid": ["bob"],
                    "givenname": ["Bob"],
                    "sn": ["User"],
                    "mail": ["bob@example.org"],
                    "fasIsPrivate": ["TRUE"],
                },
            )
        finally:
            clear_current_viewer_username()

        with (
            patch("core.views_search.search_freeipa_users", return_value=[alice]),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get("/api/v1/search?q=User")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("alice", {u["username"] for u in data["users"]})
        self.assertNotIn("bob", {u["username"] for u in data["users"]})

    def test_search_matches_groups_and_orgs_by_multiword_display_name(self) -> None:
        login_as_freeipa(self.client, "admin")

        grant_permission("admin", ASTRA_VIEW_USER_DIRECTORY)

        Organization.objects.create(name="Unrelated Org", representative="")
        _create_org_with_active_membership(name="Infra Services", representative="alice")

        groups = [
            SimpleNamespace(
                cn="infra-team",
                description="Core infra",
                fas_group=True,
                members=["alice"],
                sponsors=[],
            ),
            SimpleNamespace(
                cn="docs-team",
                description="Documentation",
                fas_group=True,
                members=["bob"],
                sponsors=[],
            ),
        ]

        client = _DummyUserFindClient(
            {
                "result": [
                    {
                        "uid": ["alice"],
                        "displayname": ["Alex Ivan Ramirez"],
                        "mail": ["alice@example.org"],
                    }
                ]
            }
        )

        with (
            patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups),
        ):
            resp = self.client.get("/api/v1/search?q=alex ir")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("alice", {u["username"] for u in data["users"]})
        self.assertEqual([g["cn"] for g in data["groups"]], ["infra-team"])
        self.assertEqual([o["name"] for o in data["orgs"]], ["Infra Services"])

    def test_search_alex_ir_recovers_user_group_org_when_phrase_lookup_is_empty(self) -> None:
        login_as_freeipa(self.client, "admin")

        grant_permission("admin", ASTRA_VIEW_USER_DIRECTORY)

        Organization.objects.create(name="Unrelated Org", representative="")
        _create_org_with_active_membership(name="Infra Services", representative="alice")

        groups = [
            SimpleNamespace(
                cn="infra-team",
                description="Core infra",
                fas_group=True,
                members=["alice"],
                sponsors=[],
            ),
            SimpleNamespace(
                cn="docs-team",
                description="Documentation",
                fas_group=True,
                members=["bob"],
                sponsors=[],
            ),
        ]

        client = _BranchingUserFindClient(
            {
                "alex ir": {"result": []},
                "alex": {
                    "result": [
                        {
                            "uid": ["alice"],
                            "displayname": ["Alex Ivan Ramirez"],
                            "mail": ["alice@example.org"],
                        }
                    ]
                },
            }
        )

        with (
            patch("core.freeipa_directory.FreeIPAUser.get_client", return_value=client),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups),
        ):
            resp = self.client.get("/api/v1/search?q=alex ir")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("alice", {u["username"] for u in data["users"]})
        self.assertEqual([g["cn"] for g in data["groups"]], ["infra-team"])
        self.assertEqual([o["name"] for o in data["orgs"]], ["Infra Services"])
        self.assertEqual([call[1].get("a_criteria") for call in client.calls], ["alex ir", "alex"])

    def test_search_returns_alphabetically_first_groups_when_truncating(self) -> None:
        login_as_freeipa(self.client, "alice")
        groups = [
            SimpleNamespace(cn=f"team-{i:02d}", description="", fas_group=True, members=[], sponsors=[])
            for i in reversed(range(10))
        ]

        with patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups):
            resp = self.client.get("/api/v1/search?q=team")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual([g["cn"] for g in resp.json()["groups"]], [f"team-{i:02d}" for i in range(7)])


class GlobalSearchTemplateCopyTests(TestCase):
    def test_placeholder_and_aria_without_directory_access(self) -> None:
        login_as_freeipa(self.client, "alice")

        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            resp = self.client.get("/groups/")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertRegex(
            html,
            re.compile(
                r"id=\"global-search-input\".*?placeholder=\"Search groups\.\.\.\".*?aria-label=\"Search groups\"",
                re.S,
            ),
        )

    def test_placeholder_and_aria_with_directory_access(self) -> None:
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_VIEW_USER_DIRECTORY)

        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            resp = self.client.get("/groups/")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertRegex(
            html,
            re.compile(
                r"id=\"global-search-input\".*?placeholder=\"Search users, groups and organizations\.\.\.\".*?aria-label=\"Search users, groups and organizations\"",
                re.S,
            ),
        )
