
import datetime
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone
from post_office.models import Email
from python_freeipa import exceptions
from requests.exceptions import ConnectionError as RequestsConnectionError

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipRequest, MembershipType, Organization
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_membership_type,
    patch_freeipa_groups,
    patch_freeipa_users,
    record_template_contexts,
)


class FreeIPAMembershipReconcileCommandTests(TestCase):
    def _group(self, cn: str, members: list[str]) -> FreeIPAGroup:
        return FreeIPAGroup(
            cn,
            {
                "cn": [cn],
                "member_user": members,
            },
        )

    def test_report_mode_alerts_and_does_not_mutate(self) -> None:
        membership_type = ensure_membership_type("individual")
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type=membership_type)

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", [])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.add_member") as add_mock,
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.remove_member") as remove_mock,
            self.assertLogs("core.management.commands.freeipa_membership_reconcile", level="INFO") as logs,
        ):
            call_command("freeipa_membership_reconcile")

        add_mock.assert_not_called()
        remove_mock.assert_not_called()

        from post_office.models import Email

        self.assertTrue(
            Email.objects.filter(
                to="admin@example.com",
                context__template_name=settings.FREEIPA_MEMBERSHIP_RECONCILE_ALERT_EMAIL_TEMPLATE_NAME,
            ).exists()
        )
        self.assertTrue(
            any("Reconciliation complete" in line for line in logs.output),
            f"Expected a reconciliation summary log, got: {logs.output}",
        )

    def test_fix_mode_applies_changes(self) -> None:
        membership_type = ensure_membership_type("individual")
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type=membership_type)

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", ["bob"])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.add_member") as add_mock,
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.remove_member") as remove_mock,
        ):
            call_command("freeipa_membership_reconcile", "--fix")

        add_mock.assert_called_once_with("alice")
        remove_mock.assert_called_once_with("bob")

    def test_alert_omits_groups_with_only_zero_counts_when_other_group_has_drift(self) -> None:
        contexts = record_template_contexts(self)
        individual_type = ensure_membership_type("individual")
        sponsorship_type, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor",
                "group_cn": "almalinux-gold",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type=individual_type)
        organization = Organization.objects.create(name="Example Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type=sponsorship_type)

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        individual_group = self._group("almalinux-individual", ["alice"])
        sponsorship_group = self._group("almalinux-gold", [])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        def _get_group(cn: str) -> FreeIPAGroup | None:
            if cn == settings.FREEIPA_ADMIN_GROUP:
                return admin_group
            if cn == "almalinux-individual":
                return individual_group
            if cn == "almalinux-gold":
                return sponsorship_group
            return self._group(cn, [])

        with (
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.get", side_effect=_get_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
        ):
            call_command("freeipa_membership_reconcile")


        [ctx] = contexts[settings.FREEIPA_MEMBERSHIP_RECONCILE_ALERT_EMAIL_TEMPLATE_NAME]
        groups = list(ctx.get("groups") or [])

        self.assertEqual([group["group_cn"] for group in groups], ["almalinux-gold"])
        self.assertEqual(groups[0]["missing_count"], 1)
        self.assertEqual(groups[0]["extra_count"], 0)
        self.assertEqual(groups[0]["errors"], [])

    def test_targeted_mode_requires_selector(self) -> None:
        with self.assertRaisesMessage(
            CommandError,
            "Targeted mode requires exactly one selector: provide --request-id or --username.",
        ):
            call_command("freeipa_membership_reconcile", "--targeted")

    def test_targeted_mode_rejects_multiple_selectors(self) -> None:
        with self.assertRaisesMessage(
            CommandError,
            "Targeted mode requires exactly one selector: use either --request-id or --username.",
        ):
            call_command(
                "freeipa_membership_reconcile",
                "--targeted",
                "--request-id",
                "1",
                "--username",
                "alice",
            )

    def test_request_id_mode_requires_approved_status(self) -> None:
        membership_type = ensure_membership_type("individual")
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type=membership_type)
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
        )

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", ["bob"])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.add_member") as add_mock,
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.remove_member") as remove_mock,
            self.assertRaisesMessage(
                CommandError,
                f"membership request ID {membership_request.pk} must be approved for targeted reconcile; status=pending",
            ),
        ):
            call_command(
                "freeipa_membership_reconcile",
                "--fix",
                "--request-id",
                str(membership_request.pk),
            )

        add_mock.assert_not_called()
        remove_mock.assert_not_called()

    def test_request_id_targeted_fix_adds_only_selected_identity(self) -> None:
        membership_type = ensure_membership_type("individual")
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type=membership_type)
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="charlie", membership_type=membership_type)
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", ["bob"])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.add_member") as add_mock,
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.remove_member") as remove_mock,
            self.assertLogs("core.management.commands.freeipa_membership_reconcile", level="INFO") as logs,
        ):
            call_command(
                "freeipa_membership_reconcile",
                "--fix",
                "--request-id",
                str(membership_request.pk),
            )

        add_mock.assert_called_once_with("alice")
        remove_mock.assert_not_called()
        self.assertTrue(
            any(
                "selector_type=request_id" in line
                and f"selector_value={membership_request.pk}" in line
                and "target=alice" in line
                and "group=almalinux-individual" in line
                and "mode=fix" in line
                and "outcome=mutated_add_only" in line
                for line in logs.output
            ),
            f"Expected targeted selector context fields, got: {logs.output}",
        )

    def test_request_id_targeted_fix_noops_when_target_not_expected(self) -> None:
        membership_type = ensure_membership_type("individual")
        Membership.objects.create(
            target_username="alice",
            membership_type=membership_type,
            expires_at=timezone.now() - datetime.timedelta(days=1),
        )
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", ["bob"])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.add_member") as add_mock,
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.remove_member") as remove_mock,
            self.assertLogs("core.management.commands.freeipa_membership_reconcile", level="INFO") as logs,
        ):
            call_command(
                "freeipa_membership_reconcile",
                "--fix",
                "--request-id",
                str(membership_request.pk),
            )

        add_mock.assert_not_called()
        remove_mock.assert_not_called()
        self.assertTrue(
            any(
                "selector_type=request_id" in line
                and f"selector_value={membership_request.pk}" in line
                and "target=alice" in line
                and "group=almalinux-individual" in line
                and "mode=fix" in line
                and "outcome=noop_target_not_expected" in line
                for line in logs.output
            ),
            f"Expected targeted no-op selector context fields, got: {logs.output}",
        )

    def test_request_id_targeted_dry_run_marks_drift_not_in_sync(self) -> None:
        membership_type = ensure_membership_type("individual")
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type=membership_type)
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", [])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            self.assertLogs("core.management.commands.freeipa_membership_reconcile", level="INFO") as logs,
        ):
            call_command(
                "freeipa_membership_reconcile",
                "--fix",
                "--dry-run",
                "--request-id",
                str(membership_request.pk),
            )

        self.assertTrue(
            any(
                "selector_type=request_id" in line
                and f"selector_value={membership_request.pk}" in line
                and "target=alice" in line
                and "group=almalinux-individual" in line
                and "mode=report" in line
                and "outcome=reported_drift" in line
                for line in logs.output
            ),
            f"Expected targeted dry-run drift outcome fields, got: {logs.output}",
        )
        self.assertFalse(
            any("outcome=noop_already_in_sync" in line for line in logs.output),
            f"Did not expect in-sync no-op outcome when drift exists, got: {logs.output}",
        )

    def test_request_id_mode_evaluates_disabled_membership_type_group(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": False,
            },
        )
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type=membership_type)
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", [])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            self.assertLogs("core.management.commands.freeipa_membership_reconcile", level="INFO") as logs,
        ):
            call_command(
                "freeipa_membership_reconcile",
                "--report",
                "--request-id",
                str(membership_request.pk),
            )

        self.assertTrue(
            any(
                "group_diff" in line
                and "group=almalinux-individual" in line
                and "mode=report" in line
                and "missing=1" in line
                for line in logs.output
            ),
            f"Expected disabled request-id group to be evaluated for drift, got: {logs.output}",
        )
        self.assertFalse(
            any("no_drift" in line for line in logs.output),
            f"Did not expect no_drift when request-id target is missing in FreeIPA, got: {logs.output}",
        )

    def test_request_id_mode_resolves_org_representative_and_group(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor",
                "group_cn": "almalinux-gold",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        org = Organization.objects.create(name="Acme", representative="repuser")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=org, membership_type=membership_type)
        membership_request = MembershipRequest.objects.create(
            requested_organization=org,
            membership_type=membership_type,
            status=MembershipRequest.Status.approved,
        )

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        gold_group = self._group("almalinux-gold", [])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, gold_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.add_member") as add_mock,
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.remove_member") as remove_mock,
        ):
            call_command(
                "freeipa_membership_reconcile",
                "--fix",
                "--request-id",
                str(membership_request.pk),
            )

        add_mock.assert_called_once_with("repuser")
        remove_mock.assert_not_called()

    def test_sponsorship_divergence_is_logged(self) -> None:
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor",
                "group_cn": "almalinux-gold",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-silver",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="Acme",
            representative="bob",
        )
        # Expired sponsorship — triggers the divergence warning.
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=timezone.now() - datetime.timedelta(days=1),
        )

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        gold_group = self._group("almalinux-gold", ["bob"])
        silver_group = self._group("almalinux-silver", [])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, gold_group, silver_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            self.assertLogs("core.management.commands.freeipa_membership_reconcile", level="WARNING") as logs,
        ):
            call_command("freeipa_membership_reconcile")

        self.assertTrue(
            any("sponsorship_divergence" in line for line in logs.output),
            f"Expected divergence warning, got: {logs.output}",
        )

    def test_dry_run_does_not_queue_alert_email(self) -> None:
        membership_type = ensure_membership_type("individual")
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type=membership_type)

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", [])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAUser.get", return_value=admin_user),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.add_member") as add_mock,
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.remove_member") as remove_mock,
        ):
            call_command("freeipa_membership_reconcile", "--dry-run")

        add_mock.assert_not_called()
        remove_mock.assert_not_called()

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="admin@example.com",
                context__template_name=settings.FREEIPA_MEMBERSHIP_RECONCILE_ALERT_EMAIL_TEMPLATE_NAME,
            ).exists()
        )

    def test_fix_mode_skips_missing_freeipa_users_instead_of_attempting_add(self) -> None:
        membership_type = ensure_membership_type("individual")
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="ghost", membership_type=membership_type)

        admin_group = self._group(settings.FREEIPA_ADMIN_GROUP, ["admin"])
        target_group = self._group("almalinux-individual", [])
        admin_user = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "mail": ["admin@example.com"],
                "memberof_group": [settings.FREEIPA_ADMIN_GROUP],
            },
        )

        with (
            patch_freeipa_groups(admin_group, target_group),
            patch_freeipa_users(admin_user),
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.add_member") as add_mock,
            patch("core.management.commands.freeipa_membership_reconcile.FreeIPAGroup.remove_member") as remove_mock,
            self.assertLogs("core.management.commands.freeipa_membership_reconcile", level="WARNING") as logs,
        ):
            call_command("freeipa_membership_reconcile", "--fix")

        add_mock.assert_not_called()
        remove_mock.assert_not_called()
        self.assertTrue(
            any("expected_user_missing" in line and "ghost" in line for line in logs.output),
            f"Expected missing-user warning, got: {logs.output}",
        )


class FreeIPAMembershipReconcileFailureTests(TestCase):
    """The command against a FreeIPA client that fails, so the real wrappers run."""

    GROUP = "almalinux-individual"

    def setUp(self) -> None:
        context = fake_freeipa_client()
        self.freeipa = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.contexts = record_template_contexts(self)
        self.freeipa.add_user("admin", mail=["admin@example.com"])
        self.freeipa.add_group(settings.FREEIPA_ADMIN_GROUP, members=["admin"])
        self.membership_type = ensure_membership_type("individual")
        # Only the group these tests set up in FreeIPA.
        MembershipType.objects.exclude(pk=self.membership_type.pk).update(enabled=False)

    def _drift(self, *, missing: tuple[str, ...] = (), extra: tuple[str, ...] = ()) -> None:
        for username in missing:
            self.freeipa.add_user(username)
            Membership.objects.create(
                expires_at=FAR_FUTURE, target_username=username, membership_type=self.membership_type
            )
        for username in extra:
            self.freeipa.add_user(username)
        self.freeipa.add_group(self.GROUP, members=extra)
        # Forget what an earlier case cached.
        cache.clear()

    def _members(self) -> list[str]:
        return sorted(self.freeipa.groups[self.GROUP]["member_user"])

    def _alerted_errors(self) -> list[str]:
        [context] = self.contexts[settings.FREEIPA_MEMBERSHIP_RECONCILE_ALERT_EMAIL_TEMPLATE_NAME]
        return [error for group in context["groups"] for error in group["errors"]]

    def test_unreachable_freeipa_stops_the_run_without_changes_or_alert(self) -> None:
        self._drift(missing=("alice",), extra=("bob",))
        # An outage must never read as "no such group" or "no such user".
        for command in ("group_find", "user_show"):
            with self.subTest(failing=command):
                self.freeipa.failures = {(command, "*"): RequestsConnectionError("down")}

                with self.assertRaises(RequestsConnectionError):
                    call_command("freeipa_membership_reconcile", "--fix")

                self.assertEqual(self.freeipa.writes, [])
                self.assertFalse(Email.objects.exists())

    def test_a_failed_change_is_alerted_and_the_others_are_still_made(self) -> None:
        self._drift(missing=("alice", "carol"), extra=("bob", "dave"))
        self.freeipa.failures = {
            ("group_add_member", "alice"): "Insufficient access",
            ("group_remove_member", "bob"): exceptions.FreeIPAError("HTTP 500", 500),
        }

        call_command("freeipa_membership_reconcile", "--fix")

        self.assertEqual(self._members(), ["bob", "carol"])
        self.assertEqual(
            self._alerted_errors(), ["add_failed:alice:FreeIPAOperationFailed", "remove_failed:bob:FreeIPAError"]
        )

    def test_limit_caps_the_changes_made(self) -> None:
        for limit, members, refused in (
            (1, ["alice", "bob", "dave"], None),
            (3, ["alice", "carol", "dave"], None),
            # A change that failed does not use up the limit.
            (1, ["bob", "carol", "dave"], "alice"),
        ):
            with self.subTest(limit=limit, refused=refused):
                Membership.objects.all().delete()
                self.contexts.clear()
                Email.objects.all().delete()
                self._drift(missing=("alice", "carol"), extra=("bob", "dave"))
                self.freeipa.failures = {("group_add_member", refused): "no such entry"} if refused else {}

                call_command("freeipa_membership_reconcile", "--fix", "--limit", str(limit))

                self.assertEqual(self._members(), members)
                self.assertIn("limit_reached", self._alerted_errors())

    def test_username_targeted_fix_adds_that_user_and_changes_nothing_else(self) -> None:
        self._drift(missing=("alice", "carol"), extra=("bob",))

        call_command("freeipa_membership_reconcile", "--fix", "--username", "alice")

        self.assertEqual(self.freeipa.written(), [("group_add_member", self.GROUP)])
        self.assertEqual(self._members(), ["alice", "bob"])

    def test_a_membership_group_missing_from_freeipa_is_alerted(self) -> None:
        self._drift(missing=("alice",))
        del self.freeipa.groups[self.GROUP]

        call_command("freeipa_membership_reconcile", "--fix")

        self.assertEqual(self.freeipa.writes, [])
        self.assertEqual(self._alerted_errors(), ["group_not_found"])

    def test_drift_with_no_admin_to_alert_queues_no_mail(self) -> None:
        self._drift(missing=("alice",))
        self.freeipa.groups[settings.FREEIPA_ADMIN_GROUP]["member_user"] = []

        with self.assertLogs("core.membership_notifications", level="ERROR") as logs:
            call_command("freeipa_membership_reconcile")

        self.assertFalse(Email.objects.exists())
        self.assertIn("no_admin_recipients", "\n".join(logs.output))

    def test_refuses_options_it_cannot_act_on(self) -> None:
        self._drift(missing=("alice",))
        approved = {"membership_type": self.membership_type, "status": MembershipRequest.Status.approved}
        user_request = MembershipRequest.objects.create(requested_username="alice", **approved)
        deleted_org_request = MembershipRequest.objects.create(deleted_organization_id=999999, **approved)
        unrepresented_org_request = MembershipRequest.objects.create(
            requested_organization=Organization.objects.create(name="Nobody Inc"), **approved
        )

        for options, message in (
            (["--report", "--fix"], "Choose only one of --report or --fix."),
            (["--fix", "--limit", "-1"], "--limit must be zero or a positive integer."),
            (["--fix", "--request-id", "999999"], "membership request ID 999999 does not exist"),
            (["--fix", "--request-id", str(user_request.pk), "--group-cn", "other"], "must match request group"),
            (["--fix", "--request-id", str(deleted_org_request.pk)], "has no organization"),
            (["--fix", "--request-id", str(unrepresented_org_request.pk)], "resolved an empty target identity"),
        ):
            with self.subTest(options=options):
                with self.assertRaisesMessage(CommandError, message):
                    call_command("freeipa_membership_reconcile", *options)

        ensure_membership_type("individual", group_cn="")
        with self.assertRaisesMessage(CommandError, "has no configured membership group"):
            call_command("freeipa_membership_reconcile", "--fix", "--request-id", str(user_request.pk))

        self.assertEqual(self.freeipa.writes, [])
