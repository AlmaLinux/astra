
import datetime
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase
from post_office.models import Email

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    grant_permission,
    patch_freeipa_users,
    record_template_contexts,
)


class MembershipCommitteePendingRequestsNotificationCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()

    def setUp(self) -> None:
        super().setUp()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

    def _create_membership_type(self) -> None:
        ensure_membership_type("individual")

    def test_command_sends_single_email_to_committee_when_pending_exists(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self._create_membership_type()
            MembershipRequest.objects.create(requested_username="req1", membership_type_id="individual")

        committee_group = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice", "bob"]})

        req1 = FreeIPAUser(
            "req1",
            {"uid": ["req1"], "mail": ["req1@example.com"], "memberof_group": []},
        )
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )
        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": []},
        )

        contexts = record_template_contexts(self)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            with self.assertLogs(
                "core.management.commands.membership_pending_requests",
                level="INFO",
            ) as logs:
                with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                    with patch_freeipa_users(req1, alice, bob):
                        with patch("core.freeipa.user.FreeIPAUser.all", return_value=[req1]) as all_mock:
                            call_command("membership_pending_requests")

        from post_office.models import Email

        emails = Email.objects.filter(
            context__template_name=settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME
        )
        self.assertEqual(emails.count(), 1)
        msg = emails.first()
        assert msg is not None
        self.assertIn("alice@example.com", msg.to)
        self.assertIn("bob@example.com", msg.to)
        self.assertIn("/membership/requests/", str(contexts[settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME]))
        all_mock.assert_called_once()
        self.assertTrue(
            any("Queued 1 email" in line for line in logs.output),
            f"Expected a summary log, got: {logs.output}",
        )

    def test_command_does_not_send_when_no_pending(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self._create_membership_type()

        committee_group = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice"]})
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch_freeipa_users(alice), patch("core.freeipa.user.FreeIPAUser.all", return_value=[alice]):
                    call_command("membership_pending_requests")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                context__template_name=settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME
            ).exists()
        )

    def test_command_skips_orphaned_pending_requests(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self._create_membership_type()
            MembershipRequest.objects.create(requested_username="ghost-user", membership_type_id="individual")

            from core.models import Organization

            org = Organization.objects.create(name="Ghost Org", representative="ghost-user")
            MembershipRequest.objects.create(
                requested_username="",
                requested_organization=org,
                membership_type_id="individual",
            )
            org.delete()

        committee_group = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice"]})
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch_freeipa_users(alice):
                    with patch("core.freeipa.user.FreeIPAUser.all", return_value=[alice]):
                        with self.assertLogs(
                            "core.management.commands.membership_pending_requests",
                            level="INFO",
                        ) as logs:
                            call_command("membership_pending_requests")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                context__template_name=settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME
            ).exists()
        )
        self.assertTrue(any("No pending membership requests." in line for line in logs.output))

    def test_dry_run_does_not_queue_email(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self._create_membership_type()
            MembershipRequest.objects.create(requested_username="req1", membership_type_id="individual")

        committee_group = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice"]})
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch_freeipa_users(alice):
                    req1 = FreeIPAUser(
                        "req1",
                        {"uid": ["req1"], "mail": ["req1@example.com"], "memberof_group": []},
                    )
                    with patch("core.freeipa.user.FreeIPAUser.all", return_value=[req1]):
                        call_command("membership_pending_requests", "--dry-run")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                context__template_name=settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME
            ).exists()
        )

    def test_command_says_why_nobody_on_the_committee_can_be_told(self) -> None:
        self._create_membership_type()
        MembershipRequest.objects.create(requested_username="req1", membership_type_id="individual")
        requester = FreeIPAUser("req1", {"uid": ["req1"], "memberof_group": []})
        unreachable = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        committee = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice"]})
        nobody = f"No email addresses found for any principals with {ASTRA_ADD_MEMBERSHIP}"
        unloadable = (
            "Unable to load FreeIPA group referenced by permission grant: "
            f"{settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP}"
        )
        # (case, group lookup, options, warning, outcome)
        cases = (
            ("no address", {"return_value": committee}, [], nobody, "Skipped; no recipients resolved."),
            ("unknown group", {"return_value": None}, [], unloadable, "Skipped; no recipients resolved."),
            (
                "lookup fails",
                {"side_effect": RuntimeError("FreeIPA is down")},
                ["--dry-run"],
                unloadable,
                "[dry-run] Would skip; no recipients resolved.",
            ),
            (
                "no grant",
                {"return_value": committee},
                [],
                f"No FreeIPA grants exist for permission: {ASTRA_ADD_MEMBERSHIP}",
                "Skipped; no recipients resolved.",
            ),
        )

        for case, lookup, options, warning, outcome in cases:
            with self.subTest(case=case):
                if case == "no grant":
                    FreeIPAPermissionGrant.objects.filter(permission=ASTRA_ADD_MEMBERSHIP).delete()
                with (
                    patch("core.freeipa.group.FreeIPAGroup.get", **lookup),
                    patch_freeipa_users(requester, unreachable),
                    patch("core.freeipa.user.FreeIPAUser.all", return_value=[requester]),
                    self.assertLogs("core.management.commands.membership_pending_requests", level="INFO") as logs,
                ):
                    call_command("membership_pending_requests", *options)

                messages = [record.getMessage() for record in logs.records]
                self.assertIn(warning, messages)
                self.assertIn(outcome, messages)

        self.assertFalse(Email.objects.exists())

    def test_command_sends_on_every_run(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self._create_membership_type()
            MembershipRequest.objects.create(requested_username="req1", membership_type_id="individual")

        committee_group = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice"]})
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )
        req1 = FreeIPAUser(
            "req1",
            {"uid": ["req1"], "mail": ["req1@example.com"], "memberof_group": []},
        )

        from post_office.models import Email

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch_freeipa_users(alice):
                    with patch("core.freeipa.user.FreeIPAUser.all", return_value=[req1]):
                        call_command("membership_pending_requests")
                    first = Email.objects.count()
                    with patch("core.freeipa.user.FreeIPAUser.all", return_value=[req1]):
                        call_command("membership_pending_requests")
                    second = Email.objects.count()

        self.assertEqual(first + 1, second)

    def test_command_includes_oldest_wait_time_for_stale_pending_requests(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 21, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self._create_membership_type()
            stale = MembershipRequest.objects.create(requested_username="req1", membership_type_id="individual")
            MembershipRequest.objects.filter(pk=stale.pk).update(
                requested_at=datetime.datetime(2026, 1, 9, 12, tzinfo=datetime.UTC),
            )
            # Older requests that are not pending, or whose user is gone, must not count as the oldest.
            approved = MembershipRequest.objects.create(
                requested_username="approved-user",
                membership_type_id="individual",
                status=MembershipRequest.Status.approved,
            )
            orphan = MembershipRequest.objects.create(requested_username="orphan-user", membership_type_id="individual")
            MembershipRequest.objects.filter(pk__in=[approved.pk, orphan.pk]).update(
                requested_at=datetime.datetime(2025, 12, 22, 12, tzinfo=datetime.UTC),
            )

        committee_group = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice"]})
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )
        req1 = FreeIPAUser(
            "req1",
            {"uid": ["req1"], "mail": ["req1@example.com"], "memberof_group": []},
        )

        contexts = record_template_contexts(self)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch_freeipa_users(alice):
                    with patch("core.freeipa.user.FreeIPAUser.all", return_value=[req1]) as all_mock:
                        call_command("membership_pending_requests")

        [ctx] = contexts[settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME]
        self.assertEqual(ctx["oldest_wait_time"], 12)
        all_mock.assert_called_once()

    def test_command_omits_oldest_wait_time_for_recent_pending_requests(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 21, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self._create_membership_type()
            recent = MembershipRequest.objects.create(requested_username="req1", membership_type_id="individual")
            MembershipRequest.objects.filter(pk=recent.pk).update(
                requested_at=datetime.datetime(2026, 1, 9, 13, tzinfo=datetime.UTC),
            )

        committee_group = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice"]})
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )
        req1 = FreeIPAUser(
            "req1",
            {"uid": ["req1"], "mail": ["req1@example.com"], "memberof_group": []},
        )

        contexts = record_template_contexts(self)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch_freeipa_users(alice):
                    with patch("core.freeipa.user.FreeIPAUser.all", return_value=[req1]):
                        call_command("membership_pending_requests")

        [ctx] = contexts[settings.MEMBERSHIP_COMMITTEE_PENDING_REQUESTS_EMAIL_TEMPLATE_NAME]
        self.assertNotIn("oldest_wait_time", ctx)
