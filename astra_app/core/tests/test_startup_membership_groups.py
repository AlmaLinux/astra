from unittest.mock import patch

import requests
from django.conf import settings
from django.test import TestCase, override_settings
from python_freeipa import exceptions

import core.startup
from core.freeipa.exceptions import FreeIPAUnavailableError
from core.models import MembershipType
from core.startup import ensure_membership_type_groups_exist
from core.tests.utils_test_data import fake_startup_freeipa

_SEEDED_MEMBERSHIP_TYPE_CODES = ["individual", "mirror", "platinum", "gold", "silver", "ruby"]
_COMMITTEE_CNS = [settings.FREEIPA_ELECTION_COMMITTEE_GROUP, settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]
_COC_CN = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN


class StartupMembershipGroupSyncTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        core.startup._membership_groups_synced = False
        # The app seeds membership types with default group CNs; blank them out
        # so each test only exercises the groups it sets up.
        MembershipType.objects.filter(code__in=_SEEDED_MEMBERSHIP_TYPE_CODES).update(group_cn="")

    def _membership_type(self, code: str, group_cn: str, sort_order: int) -> None:
        MembershipType.objects.update_or_create(
            code=code,
            defaults={
                "name": "Individual",
                "group_cn": group_cn,
                "category_id": "individual",
                "sort_order": sort_order,
                "enabled": True,
            },
        )

    def test_creates_missing_groups_and_coc_agreement(self) -> None:
        self._membership_type("individual_missing_group", "individual-members-missing", 1)

        with fake_startup_freeipa() as freeipa:
            ensure_membership_type_groups_exist()

        self.assertEqual(
            freeipa.groups,
            {"individual-members-missing": False, **dict.fromkeys(_COMMITTEE_CNS, True)},
        )
        freeipa.agreement_create.assert_called_once()
        self.assertEqual(freeipa.agreement_create.call_args.args, (_COC_CN,))
        self.assertIn("Code of Conduct", freeipa.agreement_create.call_args.kwargs["description"])

    def test_existing_groups_and_agreement_are_left_alone(self) -> None:
        self._membership_type("individual_existing", "individual-members-existing", 1)

        with fake_startup_freeipa(
            groups={"individual-members-existing": False, **dict.fromkeys(_COMMITTEE_CNS, True)},
            agreements={_COC_CN},
        ) as freeipa:
            ensure_membership_type_groups_exist()

        freeipa.group_create.assert_not_called()
        freeipa.agreement_create.assert_not_called()

    def test_agreement_created_by_a_concurrent_worker_is_not_an_error(self) -> None:
        with (
            fake_startup_freeipa(groups=dict.fromkeys(_COMMITTEE_CNS, True)) as freeipa,
            patch("core.startup.FreeIPAFASAgreement.create", side_effect=exceptions.DuplicateEntry("exists", 4002)),
        ):
            ensure_membership_type_groups_exist()

        self.assertTrue(core.startup._membership_groups_synced)
        freeipa.agreement_get.assert_called_once()

    def test_membership_type_group_that_is_a_fas_group_is_logged_not_fatal(self) -> None:
        self._membership_type("individual_fas_group", "individual-members-fas", 2)
        self._membership_type("individual_missing_group", "individual-members-ok", 3)

        with (
            fake_startup_freeipa(groups={"individual-members-fas": True}) as freeipa,
            self.assertLogs("core.startup", level="ERROR") as log_context,
        ):
            ensure_membership_type_groups_exist()

        self.assertTrue(any("individual-members-fas" in message for message in log_context.output))
        # The bad group is left alone; every other group is still synced.
        self.assertEqual(freeipa.groups["individual-members-fas"], True)
        self.assertIn("individual-members-ok", freeipa.groups)

        # Not remembered as synced, so the next boot checks (and logs) again.
        core.startup._membership_groups_synced = False
        with (
            fake_startup_freeipa(groups={"individual-members-fas": True}) as freeipa,
            self.assertLogs("core.startup", level="ERROR"),
        ):
            ensure_membership_type_groups_exist()
        self.assertTrue(freeipa.group_get.called)

    def test_rejects_committee_groups_that_are_not_fas_groups(self) -> None:
        with fake_startup_freeipa(groups={settings.FREEIPA_ELECTION_COMMITTEE_GROUP: False}):
            with self.assertRaisesMessage(ValueError, settings.FREEIPA_ELECTION_COMMITTEE_GROUP):
                ensure_membership_type_groups_exist()

    def test_connection_error_logs_warning_and_allows_startup(self) -> None:
        self._membership_type("individual_connection_error", "individual-members-conn-error", 3)

        with (
            patch(
                "core.startup.FreeIPAGroup.get",
                side_effect=requests.exceptions.ConnectionError(),
            ),
            patch("core.startup.time.sleep"),
            self.assertLogs("core.startup", level="WARNING") as log_context,
        ):
            ensure_membership_type_groups_exist()

        self.assertTrue(
            any(
                "FreeIPA unavailable" in message
                for message in log_context.output
            ),
        )

    def test_unavailable_error_logs_warning_and_allows_startup(self) -> None:
        self._membership_type("individual_unavailable_error", "individual-members-unavailable", 4)

        with (
            patch(
                "core.startup.FreeIPAGroup.get",
                side_effect=FreeIPAUnavailableError("unavailable"),
            ),
            patch("core.startup.time.sleep"),
            self.assertLogs("core.startup", level="WARNING") as log_context,
        ):
            ensure_membership_type_groups_exist()

        self.assertTrue(
            any(
                "FreeIPA unavailable" in message
                for message in log_context.output
            ),
        )


class StartupMembershipGroupSyncCacheTests(TestCase):
    """A worker respawn must not repeat the FreeIPA round-trips a sibling worker just did."""

    def setUp(self) -> None:
        super().setUp()
        core.startup._membership_groups_synced = False
        MembershipType.objects.filter(code__in=_SEEDED_MEMBERSHIP_TYPE_CODES).update(group_cn="")
        self._set_group_cn("cache-test-members")

    def _set_group_cn(self, group_cn: str) -> None:
        MembershipType.objects.update_or_create(
            code="cache_test_type",
            defaults={
                "name": "Cache test",
                "group_cn": group_cn,
                "category_id": "individual",
                "sort_order": 5,
                "enabled": True,
            },
        )

    def _resync(self) -> None:
        core.startup._membership_groups_synced = False
        ensure_membership_type_groups_exist()

    def test_second_worker_boot_skips_freeipa_once_a_sync_succeeded(self) -> None:
        with fake_startup_freeipa() as freeipa:
            ensure_membership_type_groups_exist()
            calls_after_first_sync = freeipa.group_get.call_count
            self._resync()

        self.assertEqual(freeipa.group_get.call_count, calls_after_first_sync)
        self.assertEqual(freeipa.agreement_get.call_count, 1)
        self.assertTrue(core.startup._membership_groups_synced)

    def test_changed_membership_group_is_synced_even_after_a_recent_sync(self) -> None:
        with fake_startup_freeipa() as freeipa:
            ensure_membership_type_groups_exist()
            self._set_group_cn("cache-test-members-renamed")
            self._resync()

        self.assertIn("cache-test-members-renamed", freeipa.groups)

    def test_changed_committee_group_is_synced_even_after_a_recent_sync(self) -> None:
        with fake_startup_freeipa() as freeipa:
            ensure_membership_type_groups_exist()
            with override_settings(FREEIPA_ELECTION_COMMITTEE_GROUP="renamed-election-committee"):
                self._resync()

        self.assertIs(freeipa.groups["renamed-election-committee"], True)

    def test_changed_coc_agreement_is_synced_even_after_a_recent_sync(self) -> None:
        with fake_startup_freeipa() as freeipa:
            ensure_membership_type_groups_exist()
            with override_settings(COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN="Renamed Code of Conduct"):
                self._resync()

        self.assertIn("Renamed Code of Conduct", freeipa.agreements)

    def test_failed_sync_is_not_remembered(self) -> None:
        with (
            patch("core.startup.FreeIPAGroup.get", side_effect=FreeIPAUnavailableError("down")),
            patch("core.startup.time.sleep"),
        ):
            ensure_membership_type_groups_exist()

        with fake_startup_freeipa() as freeipa:
            ensure_membership_type_groups_exist()

        self.assertIn("cache-test-members", freeipa.groups)
