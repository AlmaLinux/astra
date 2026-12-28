import io
from unittest.mock import call, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from requests.exceptions import ConnectionError as RequestsConnectionError

from core.freeipa.group import FreeIPAGroup
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import patch_freeipa_groups


class FreeIPATeamLeadsSyncCommandTests(TestCase):
    def _group(
        self,
        cn: str,
        *,
        members: list[str] | None = None,
        member_groups: list[str] | None = None,
        sponsors: list[str] | None = None,
        sponsor_groups: list[str] | None = None,
    ) -> FreeIPAGroup:
        return FreeIPAGroup(
            cn,
            {
                "cn": [cn],
                "member_user": members or [],
                "member_group": member_groups or [],
                "membermanager_user": sponsors or [],
                "membermanager_group": sponsor_groups or [],
            },
        )

    @override_settings(
        MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN="custom_source",
        MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN="custom_destination",
    )
    def test_command_creates_non_fas_destination_from_fixed_source(self) -> None:
        stdout = io.StringIO()
        source_group = self._group(
            "custom_source",
            member_groups=["sig1", "sig2"],
        )
        sig1 = self._group("sig1", sponsors=["jimbo"], sponsor_groups=["board_of_directors"])
        sig2 = self._group("sig2", sponsors=["james"])
        destination_group = self._group("custom_destination")

        with (
            patch_freeipa_groups(source_group, sig1, sig2),
            patch("core.freeipa.group.FreeIPAGroup.create", return_value=destination_group) as create_mock,
            patch.object(FreeIPAGroup, "add_member") as add_member_mock,
            patch.object(FreeIPAGroup, "remove_member") as remove_member_mock,
            patch.object(FreeIPAGroup, "remove_member_group") as remove_member_group_mock,
            patch.object(FreeIPAGroup, "remove_sponsor_group") as remove_sponsor_group_mock,
        ):
            call_command("freeipa_team_leads_sync", stdout=stdout)

        create_mock.assert_called_once_with("custom_destination", fas_group=False)
        add_member_mock.assert_has_calls([call("james"), call("jimbo")], any_order=True)
        remove_member_mock.assert_not_called()
        remove_member_group_mock.assert_not_called()
        remove_sponsor_group_mock.assert_not_called()
        self.assertIn("Created destination group custom_destination.", stdout.getvalue())
        self.assertIn("Adding 2 user(s): james, jimbo", stdout.getvalue())

    @override_settings(
        MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN="custom_source",
        MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN="custom_destination",
    )
    def test_command_reuses_destination_and_repairs_drift(self) -> None:
        stdout = io.StringIO()
        source_group = self._group(
            "custom_source",
            member_groups=["sig1", "sig2"],
        )
        sig1 = self._group("sig1", sponsors=["jimbo"], sponsor_groups=["board_of_directors"])
        sig2 = self._group("sig2", sponsors=["james"])
        destination_group = self._group(
            "custom_destination",
            members=["extra-user"],
            member_groups=["legacy-nested"],
            sponsors=["legacy-sponsor-user"],
            sponsor_groups=["legacy-manager-group"],
        )

        with (
            patch_freeipa_groups(source_group, sig1, sig2, destination_group),
            patch("core.freeipa.group.FreeIPAGroup.create") as create_mock,
            patch.object(FreeIPAGroup, "add_member") as add_member_mock,
            patch.object(FreeIPAGroup, "remove_member") as remove_member_mock,
            patch.object(FreeIPAGroup, "remove_member_group") as remove_member_group_mock,
            patch.object(FreeIPAGroup, "remove_sponsor") as remove_sponsor_mock,
            patch.object(FreeIPAGroup, "remove_sponsor_group") as remove_sponsor_group_mock,
        ):
            call_command("freeipa_team_leads_sync", stdout=stdout)

        create_mock.assert_not_called()
        add_member_mock.assert_has_calls([call("james"), call("jimbo")], any_order=True)
        remove_member_mock.assert_called_once_with("extra-user")
        remove_member_group_mock.assert_called_once_with("legacy-nested")
        remove_sponsor_mock.assert_called_once_with("legacy-sponsor-user")
        remove_sponsor_group_mock.assert_called_once_with("legacy-manager-group")
        self.assertIn("Removing 1 direct user(s): extra-user", stdout.getvalue())
        self.assertIn("Removing 1 nested group(s): legacy-nested", stdout.getvalue())
        self.assertIn("Removing 1 sponsor user(s): legacy-sponsor-user", stdout.getvalue())
        self.assertIn("Removing 1 sponsor group(s): legacy-manager-group", stdout.getvalue())
        self.assertIn("Adding 2 user(s): james, jimbo", stdout.getvalue())

    @override_settings(
        MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN="custom_source",
        MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN="custom_destination",
    )
    def test_command_fails_and_changes_nothing_when_freeipa_cannot_name_the_team_leads(self) -> None:
        for case, failures, member_groups, message in (
            ("down", {("group_find", "*"): RequestsConnectionError("unreachable")}, ["sig1"], "unreachable"),
            ("no source group", {}, None, "group not found: custom_source"),
            # A team that can't be read must not have its leads removed.
            ("child group missing", {}, ["sig1", "sig-gone"], "group not found: sig-gone"),
        ):
            with self.subTest(case=case), fake_freeipa_client() as freeipa:
                freeipa.add_group("sig1", sponsors=["jimbo"])
                freeipa.add_group("custom_destination", members=["james"])
                if member_groups is not None:
                    freeipa.add_group("custom_source", member_groups=member_groups)
                freeipa.failures = failures

                with self.assertRaisesMessage(CommandError, message):
                    call_command("freeipa_team_leads_sync", stdout=io.StringIO())

                self.assertEqual(freeipa.writes, [])

    @override_settings(
        MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN="custom_source",
        MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN="custom_destination",
    )
    def test_command_reports_a_change_freeipa_refuses_halfway_as_a_failure(self) -> None:
        stdout = io.StringIO()
        with fake_freeipa_client() as freeipa:
            for username in ("james", "jimbo", "old"):
                freeipa.add_user(username)
            freeipa.add_group("custom_source", member_groups=["sig1"])
            freeipa.add_group("sig1", sponsors=["james", "jimbo"])
            freeipa.add_group("custom_destination", members=["old"])
            freeipa.failures = {("group_add_member", "jimbo"): "Insufficient access"}

            with self.assertRaisesMessage(CommandError, "Insufficient access"):
                call_command("freeipa_team_leads_sync", stdout=stdout)

            self.assertEqual(freeipa.groups["custom_destination"]["member_user"], ["james"])
            self.assertNotIn("Synchronized", stdout.getvalue())

            # The next run finishes the job, and the one after finds nothing to do.
            freeipa.failures = {}
            call_command("freeipa_team_leads_sync", stdout=stdout)
            self.assertEqual(freeipa.groups["custom_destination"]["member_user"], ["james", "jimbo"])
            freeipa.writes.clear()
            stdout = io.StringIO()

            call_command("freeipa_team_leads_sync", stdout=stdout)

        self.assertEqual(freeipa.writes, [])
        self.assertIn("No changes required.", stdout.getvalue())

    @override_settings(
        MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN="custom_source",
        MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN="custom_destination",
    )
    def test_command_fails_when_the_destination_group_cannot_be_read_back(self) -> None:
        with fake_freeipa_client() as freeipa:
            freeipa.add_group("custom_source")
            # FreeIPA accepts the new group, but the lookup that follows does not find it yet.
            freeipa.group_add = lambda cn, **_options: {"result": {}}

            with self.assertRaisesMessage(CommandError, "Failed to create FreeIPA group: custom_destination"):
                call_command("freeipa_team_leads_sync", stdout=io.StringIO())

    @override_settings(
        MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN="custom_source",
        MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN="custom_destination",
    )
    def test_command_dry_run_lists_the_leads_of_a_destination_that_does_not_exist_yet(self) -> None:
        stdout = io.StringIO()
        with fake_freeipa_client() as freeipa:
            freeipa.add_group("custom_source", member_groups=["sig1"])
            freeipa.add_group("sig1", sponsors=["jimbo"])

            call_command("freeipa_team_leads_sync", "--dry-run", stdout=stdout)

        self.assertEqual(freeipa.writes, [])
        self.assertIn("Adding 1 user(s): jimbo", stdout.getvalue())

    @override_settings(
        MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN="custom_source",
        MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN="custom_destination",
    )
    def test_command_dry_run_reports_without_mutating(self) -> None:
        stdout = io.StringIO()

        with patch(
            "core.management.commands.freeipa_team_leads_sync.sync_materialized_team_leads_group",
            return_value={
                "dry_run": True,
                "source_group_cn": "custom_source",
                "destination_group_cn": "custom_destination",
                "create_destination": False,
                "add_members": ["james", "jimbo"],
                "remove_members": ["legacy-user"],
                "remove_member_groups": ["legacy-nested"],
                "remove_sponsors": ["legacy-sponsor-user"],
                "remove_sponsor_groups": ["legacy-manager-group"],
            },
        ) as sync_mock:
            call_command("freeipa_team_leads_sync", "--dry-run", stdout=stdout)

        sync_mock.assert_called_once_with(dry_run=True)
        self.assertIn("[dry-run] Team-leads sync custom_source -> custom_destination", stdout.getvalue())
        self.assertIn("Adding 2 user(s): james, jimbo", stdout.getvalue())
        self.assertIn("Removing 1 direct user(s): legacy-user", stdout.getvalue())
        self.assertIn("Removing 1 nested group(s): legacy-nested", stdout.getvalue())
        self.assertIn("Removing 1 sponsor user(s): legacy-sponsor-user", stdout.getvalue())
        self.assertIn("Removing 1 sponsor group(s): legacy-manager-group", stdout.getvalue())