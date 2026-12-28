"""The FreeIPA user, group and agreement classes when FreeIPA fails or answers oddly.

A fake service client stands in for FreeIPA, so the retry wrapper, the `failed` payload check and cache
invalidation run.
"""

import datetime
from typing import override

from django.core.cache import cache
from django.test import TestCase
from python_freeipa import exceptions
from requests.exceptions import ConnectionError as RequestsConnectionError

from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAEmailIndex, FreeIPAUser
from core.freeipa.utils import parse_freeipa_datetime
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import grant_permission, make_freeipa_user


class _FakeClientTestCase(TestCase):
    @override
    def setUp(self) -> None:
        context = fake_freeipa_client()
        self.freeipa = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)


class GroupWrapperTests(_FakeClientTestCase):
    def test_a_failed_listing_is_not_remembered(self) -> None:
        self.freeipa.add_group("sig")
        self.freeipa.failures = {("group_find", "*"): RequestsConnectionError("down")}
        self.assertEqual(FreeIPAGroup.all(), [])

        self.freeipa.failures = {}

        self.assertEqual([group.cn for group in FreeIPAGroup.all()], ["sig"])

    def test_the_fas_flag_freeipa_sends_decides_over_the_object_class(self) -> None:
        for data, expected in (
            ({"fasgroup": ["TRUE"]}, True),
            ({"fasgroup": "false", "objectclass": ["fasgroup"]}, False),
            ({"fasgroup": [True]}, True),
            ({"objectclass": ["top", "fasGroup"]}, True),
            ({}, False),
        ):
            with self.subTest(data=data):
                self.assertIs(FreeIPAGroup("sig", data).fas_group, expected)

    def test_a_lone_string_from_freeipa_is_one_member(self) -> None:
        self.assertEqual(FreeIPAGroup("sig", {"member_user": " alice "}).members, ["alice"])

    def test_save_writes_only_changes_and_reports_a_refusal(self) -> None:
        self.freeipa.add_group("sig", description=["Old"])
        group = FreeIPAGroup.get("sig")

        group.save()
        self.assertEqual(self.freeipa.writes, [])

        group.description = "New"
        self.freeipa.failures = {("group_mod", "sig"): exceptions.ValidationError("too long", 3009)}
        with self.assertRaisesMessage(exceptions.ValidationError, "too long"):
            group.save()

        # FreeIPA took the change; only the read that re-warms the cache failed.
        self.freeipa.failures = {("group_find", "sig"): RequestsConnectionError("down")}
        group.save()
        self.assertEqual(self.freeipa.written()[-1], ("group_mod", "sig"))

    def test_nesting_succeeds_although_the_child_cannot_be_read_afterwards(self) -> None:
        self.freeipa.add_group("sig")
        self.freeipa.add_group("child")
        self.freeipa.failures = {("group_find", "child"): RequestsConnectionError("down")}

        with self.assertLogs("core.backends", level="ERROR"):
            FreeIPAGroup("sig").add_member_group("child")

        self.assertEqual(self.freeipa.groups["sig"]["member_group"], ["child"])

    def test_blank_names_are_never_sent(self) -> None:
        self.freeipa.add_group("sig")
        group = FreeIPAGroup("sig")

        for change in (
            group.add_sponsor,
            group.remove_sponsor,
            group.add_sponsor_group,
            group.remove_sponsor_group,
            group.add_member_group,
            group.remove_member_group,
        ):
            with self.subTest(change=change.__name__):
                change("")

        self.assertEqual(self.freeipa.writes, [])

    def test_recursive_members_cope_with_loops_and_missing_groups_but_not_with_failures(self) -> None:
        self.freeipa.add_group("top", members=["alice"], member_groups=["a", "b", "gone"], objectclass=["fasgroup"])
        self.freeipa.add_group("a", members=["bob"], member_groups=["top"], objectclass=["fasgroup"])
        self.freeipa.add_group("b", members=["carol"], member_groups=["deep"])
        self.freeipa.add_group("deep", members=["dave"])

        with self.subTest("a branch that can't be read"):
            self.freeipa.failures = {("group_find", "deep"): RequestsConnectionError("down")}
            group = FreeIPAGroup.get("top")
            with self.assertRaises(RequestsConnectionError):
                group.member_usernames_recursive()

        with self.subTest("loop and missing child, once FreeIPA answers again"):
            self.freeipa.failures = {}
            self.assertEqual(group.member_usernames_recursive(), {"alice", "bob", "carol", "dave"})

        with self.subTest("only FAS groups count"):
            self.assertEqual(FreeIPAGroup.get("top").member_usernames_recursive(fas_only=True), {"alice", "bob"})
            self.assertEqual(FreeIPAGroup.get("b").member_usernames_recursive(fas_only=True), set())

    def test_a_change_already_in_place_is_not_a_failure(self) -> None:
        self.freeipa.add_user("alice")
        self.freeipa.add_group("sig", members=["alice"])
        self.freeipa.add_agreement("coc", users=["alice"])
        group = FreeIPAGroup("sig")
        agreement = FreeIPAFASAgreement.get("coc")

        for case, command, change, reason in (
            ("add member", "group_add_member", lambda: group.add_member("alice"), "This entry is already a member"),
            ("remove member", "group_remove_member", lambda: group.remove_member("bob"), "This entry is not a member"),
            ("sign", "fasagreement_add_user", lambda: agreement.add_user("alice"), "This entry is already a member"),
            ("unsign", "fasagreement_remove_user", lambda: agreement.remove_user("bob"), "This entry is not a member"),
        ):
            with self.subTest(case=case):
                self.freeipa.failures = {(command, "*"): reason}

                change()

                self.freeipa.failures = {(command, "*"): "Insufficient access"}
                with self.assertRaisesMessage(FreeIPAOperationFailed, "Insufficient access"):
                    change()


class AgreementWrapperTests(_FakeClientTestCase):
    def test_a_listing_freeipa_refuses_is_empty_and_odd_rows_are_skipped(self) -> None:
        self.freeipa.failures = {("fasagreement_find", "*"): exceptions.FreeIPAError("unknown command", 500)}
        self.assertEqual(FreeIPAFASAgreement.all(), [])

        self.freeipa.failures = {}
        rows = ["junk", {"description": ["no name"]}, {"cn": ["coc"], "ipaenabledflag": ["?"]}]
        self.freeipa._request = lambda *_args, **_kwargs: {"result": rows}

        (agreement,) = FreeIPAFASAgreement.all()

        self.assertEqual(agreement.cn, "coc")
        # An unreadable flag must not stop the agreement from gating memberships.
        self.assertTrue(agreement.enabled)

    def test_a_failed_lookup_is_not_remembered_as_missing(self) -> None:
        self.freeipa.add_agreement("coc")
        self.freeipa.failures = {("fasagreement_show", "coc"): exceptions.FreeIPAError("broke", 500)}
        self.assertIsNone(FreeIPAFASAgreement.get("coc"))

        self.freeipa.failures = {}

        self.assertIsNotNone(FreeIPAFASAgreement.get("coc"))

    def test_an_agreement_that_vanishes_during_a_change_has_nothing_linked(self) -> None:
        for change in ("add_user", "remove_user"):
            with self.subTest(change=change):
                self.freeipa.add_agreement("coc", users=["alice"])
                cache.clear()
                agreement = FreeIPAFASAgreement.get("coc")
                request = self.freeipa._request

                def delete_after_change(
                    method: str, args: list[str], params: dict[str, object], request=request, change=change
                ):
                    result = request(method, args, params)
                    if method == f"fasagreement_{change}":
                        del self.freeipa.agreements["coc"]
                    return result

                self.freeipa._request = delete_after_change

                if change == "add_user":
                    with self.assertRaisesMessage(FreeIPAOperationFailed, "did not persist"):
                        agreement.add_user("bob")
                else:
                    agreement.remove_user("alice")
                self.freeipa._request = request


class UserWrapperTests(_FakeClientTestCase):
    def test_a_user_only_the_search_finds_is_still_found(self) -> None:
        self.freeipa.add_user("alice", mail=["alice@example.com"])

        def user_show(username: str, **_options: object) -> dict[str, object]:
            raise exceptions.NotFound("not found", 4001)

        self.freeipa.user_show = user_show

        self.assertEqual(FreeIPAUser.get("alice").email, "alice@example.com")

    def test_usernames_by_email_ignore_malformed_answers(self) -> None:
        for answer, expected in (
            (None, []),
            ({"count": 1, "result": "junk"}, []),
            ({"count": 3, "result": ["junk", {"uid": "Alice"}, {"uid": ["bob", ""]}]}, ["alice", "bob"]),
        ):
            with self.subTest(answer=answer):
                self.freeipa.user_find = lambda answer=answer, **_options: answer

                self.assertEqual(FreeIPAUser.find_usernames_by_email("a@example.com"), expected)

    def test_a_blank_email_matches_nobody_without_asking_freeipa(self) -> None:
        # FreeIPA ignores an empty option, so searching for it would answer with every user.
        self.freeipa.user_find = lambda **_options: {"count": 1, "result": [{"uid": ["alice"]}]}

        self.assertEqual(FreeIPAUser.find_usernames_by_email("  "), [])

    def test_the_directory_listing_skips_rows_that_are_no_user(self) -> None:
        self.freeipa.user_find = lambda **_options: {"result": ["junk", {"cn": ["no uid"]}, {"uid": ["alice"]}]}

        self.assertEqual([user.username for user in FreeIPAUser.all()], ["alice"])

    def test_a_bulk_email_lookup_that_fails_matches_nobody_and_is_retried(self) -> None:
        index = FreeIPAEmailIndex()
        self.freeipa.add_user("alice", mail=["alice@example.com"])
        self.freeipa.failures = {("user_find", "*"): RequestsConnectionError("down")}
        with self.assertLogs("core.backends", level="ERROR"):
            self.assertEqual(index.usernames_for("alice@example.com"), [])

        self.freeipa.failures = {}

        self.assertEqual(index.usernames_for("alice@example.com"), ["alice"])

    def test_no_permission_is_held_over_a_particular_object(self) -> None:
        grant_permission("alice", "core.add_election")
        grant_permission("sig", "core.view_membership", principal_type="group")
        user = make_freeipa_user("alice", groups=["sig"])

        self.assertTrue(user.has_perms(["core.add_election", "core.view_membership"]))
        self.assertTrue(user.has_module_perms("core"))
        self.assertFalse(user.has_module_perms("auth"))
        self.assertFalse(user.has_perm("core.add_election", object()))
        self.assertFalse(user.has_perm("core.view_membership", object()))
        self.assertEqual(user.get_all_permissions(object()), set())
        self.assertEqual(user.get_user_permissions(object()), set())
        self.assertEqual(user.get_group_permissions(object()), set())

    def test_a_date_freeipa_garbles_is_no_date(self) -> None:
        for value, expected in (
            ([{"__datetime__": "20260301120000Z"}], datetime.datetime(2026, 3, 1, 12, tzinfo=datetime.UTC)),
            ([{"__datetime__": "tomorrow"}], None),
            (["20260301120000Z"], None),
            ([], None),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_freeipa_datetime(value), expected)
