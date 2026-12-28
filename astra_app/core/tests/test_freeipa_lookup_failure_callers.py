from unittest.mock import patch

import requests
from django.test import TestCase

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.membership_notifications import _active_user_emails, admin_group_emails
from core.membership_request_workflow import _build_membership_target
from core.models import MembershipRequest
from core.user_helpers import user_list_items_for_usernames
from core.views_elections._helpers import _load_candidate_users


def _user(username: str, *, email: str = "") -> FreeIPAUser:
    return FreeIPAUser(username, {"uid": [username], "mail": [email] if email else [], "memberof_group": []})


def _get_failing_for(*failing: str):
    """A `FreeIPAUser.get` replacement that times out for `failing` and knows everyone else."""

    def fake_get(username: str, **_kwargs: object) -> FreeIPAUser:
        if username in failing:
            raise requests.exceptions.Timeout("read timed out")
        return _user(username, email=f"{username}@example.com")

    return fake_get


class FreeIPALookupFailureCallerTests(TestCase):
    """Batches and display helpers degrade per entry when one lookup fails; they don't abort."""

    def test_active_user_emails_skips_the_user_whose_lookup_fails(self) -> None:
        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_failing_for("bob")):
            emails = _active_user_emails(["alice", "bob", "carol"])

        self.assertEqual(emails, ["alice@example.com", "carol@example.com"])

    def test_admin_group_emails_is_empty_when_the_group_lookup_fails(self) -> None:
        with (
            self.settings(FREEIPA_ADMIN_GROUP="admins"),
            patch("core.freeipa.group.FreeIPAGroup.get", side_effect=requests.exceptions.Timeout("read timed out")),
        ):
            self.assertEqual(admin_group_emails(), [])

    def test_admin_group_emails_logs_a_group_in_which_nobody_has_an_address(self) -> None:
        admins = FreeIPAGroup("admins", {"member_user": ["alice"]})

        with (
            self.settings(FREEIPA_ADMIN_GROUP="admins"),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=admins),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=_user("alice")),
            self.assertLogs("core.membership_notifications", level="ERROR") as logs,
        ):
            self.assertEqual(admin_group_emails(), [])

        self.assertIn("no_admin_recipients", logs.output[0])

    def test_membership_target_without_recipient_when_the_user_lookup_fails(self) -> None:
        membership_request = MembershipRequest(requested_username="alice")

        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_failing_for("alice")):
            target = _build_membership_target(membership_request)

        self.assertEqual(target.email, "")
        self.assertEqual(target.target_username, "alice")

    def test_election_candidates_keep_a_username_stub_when_a_lookup_fails(self) -> None:
        with patch("core.freeipa.user.FreeIPAUser.get_many", side_effect=requests.exceptions.Timeout("read timed out")):
            users = _load_candidate_users({"alice", "bob"})

        self.assertEqual(set(users), {"alice", "bob"})
        self.assertEqual(users["bob"].username, "bob")
        self.assertEqual(users["bob"].email, "")

    def test_user_list_items_keep_a_blank_entry_when_a_lookup_fails(self) -> None:
        with patch("core.freeipa.user.FreeIPAUser.get_many", side_effect=requests.exceptions.Timeout("read timed out")):
            items = user_list_items_for_usernames(["alice", "bob"])

        self.assertEqual([item["username"] for item in items], ["alice", "bob"])
        self.assertEqual([item["full_name"] for item in items], ["", ""])
