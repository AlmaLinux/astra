
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from core.freeipa.group import FreeIPAGroup
from core.freeipa.utils import _group_cache_key, _user_cache_key


class _NestedGroupClient:
    """Fake service client: membership RPCs succeed, refetches find nothing."""

    def group_add_member(self, cn: str, **_kwargs: object) -> dict[str, object]:
        return {"completed": 1, "failed": {"member": {"user": [], "group": []}}}

    def group_remove_member(self, cn: str, **_kwargs: object) -> dict[str, object]:
        return {"completed": 1, "failed": {"member": {"user": [], "group": []}}}

    def group_find(self, **_kwargs: object) -> dict[str, object]:
        return {"count": 0, "result": []}


class FreeIPAGroupNestedMembershipCacheTests(TestCase):
    """Nesting a group changes memberofindirect_group of every user below it."""

    def setUp(self) -> None:
        cache.set(_group_cache_key("parent"), {"cn": ["parent"], "member_user": [], "member_group": []})
        cache.set(_group_cache_key("child"), {"cn": ["child"], "member_user": ["bob"], "member_group": []})
        cache.set(_user_cache_key("bob"), {"uid": ["bob"], "memberof_group": ["child"]})

    def _assert_child_and_its_users_invalidated(self) -> None:
        self.assertIsNone(cache.get(_group_cache_key("child")))
        self.assertIsNone(cache.get(_user_cache_key("bob")))

    def test_add_member_group_invalidates_child_group_and_its_users(self) -> None:
        with patch("core.freeipa.group.FreeIPAGroup.get_client", return_value=_NestedGroupClient()):
            FreeIPAGroup("parent").add_member_group("child")

        self._assert_child_and_its_users_invalidated()

    def test_remove_member_group_invalidates_child_group_and_its_users(self) -> None:
        with patch("core.freeipa.group.FreeIPAGroup.get_client", return_value=_NestedGroupClient()):
            FreeIPAGroup("parent").remove_member_group("child")

        self._assert_child_and_its_users_invalidated()


class FreeIPAGroupRecursiveMembersTests(TestCase):
    def test_recursive_member_count_includes_nested_groups_and_dedupes(self) -> None:
        parent = FreeIPAGroup(
            "parent",
            {
                "cn": ["parent"],
                "member_user": ["alice"],
                "member_group": ["child"],
                "objectclass": ["fasgroup"],
            },
        )
        child = FreeIPAGroup(
            "child",
            {
                "cn": ["child"],
                "member_user": ["alice", "bob"],
                "member_group": ["grand"],
                "objectclass": ["fasgroup"],
            },
        )
        grand = FreeIPAGroup(
            "grand",
            {
                "cn": ["grand"],
                "member_user": ["carol"],
                "member_group": [],
                "objectclass": ["fasgroup"],
            },
        )

        def _fake_get(cn: str):
            return {"parent": parent, "child": child, "grand": grand}.get(cn)

        with patch("core.freeipa.group.FreeIPAGroup.get", side_effect=_fake_get):
            usernames = parent.member_usernames_recursive()

        self.assertEqual(usernames, {"alice", "bob", "carol"})
        self.assertEqual(parent.member_count_recursive(), 3)

    def test_recursive_member_count_skips_non_fasgroup_nested_groups(self) -> None:
        parent = FreeIPAGroup(
            "parent",
            {
                "cn": ["parent"],
                "member_user": ["alice"],
                "member_group": ["child", "legacy"],
                "fasgroup": True,
            },
        )
        child = FreeIPAGroup(
            "child",
            {
                "cn": ["child"],
                "member_user": ["bob"],
                "member_group": [],
                "objectclass": ["fasgroup"],
            },
        )
        legacy = FreeIPAGroup(
            "legacy",
            {
                "cn": ["legacy"],
                "member_user": ["carol"],
                "member_group": [],
                "objectclass": [],
            },
        )

        def _fake_get(cn: str):
            return {"child": child, "legacy": legacy}.get(cn)

        with patch("core.freeipa.group.FreeIPAGroup.get", side_effect=_fake_get):
            usernames = parent.member_usernames_recursive(fas_only=True)

        self.assertEqual(usernames, {"alice", "bob"})
