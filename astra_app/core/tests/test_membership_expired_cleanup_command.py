
import datetime
from collections.abc import Callable
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import Email, EmailTemplate

from core import signals as astra_signals
from core.freeipa.user import FreeIPAUser
from core.membership_request_workflow import create_approved_membership_request
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.public_urls import normalize_public_base_url
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import (
    create_membership_log_with_side_effects,
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    make_freeipa_user,
    patch_freeipa_users,
    record_template_contexts,
)


class MembershipExpiredCleanupCommandTests(TestCase):
    def setUp(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={
                "is_organization": True,
                "sort_order": 1,
            },
        )

        EmailTemplate.objects.filter(
            name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME
        ).delete()
        EmailTemplate.objects.create(
            name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            subject="Membership expired",
            content="Membership expired",
            html_content="<p>Membership expired</p>",
        )
        EmailTemplate.objects.filter(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME
        ).delete()
        EmailTemplate.objects.create(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            subject="Sponsorship expired",
            content="Sponsorship expired",
            html_content="<p>Sponsorship expired</p>",
        )

    def test_command_removes_group_deletes_row_and_sends_email(self) -> None:
        ensure_membership_type("individual")

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "fasTimezone": ["UTC"],
                "memberof_group": ["almalinux-individual"],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            expired_at = timezone.now() - datetime.timedelta(days=1)
            create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expired_at,
            )

            self.assertTrue(
                Membership.objects.filter(target_username="alice", membership_type_id="individual").exists()
            )

            with (
                patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
                patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
                patch("core.signals.membership_expired.send", autospec=True) as membership_expired_send_mock,
            ):
                    call_command("membership_expired_cleanup")

        remove_mock.assert_called_once()
        membership_expired_send_mock.assert_called_once_with(
            sender=astra_signals.MembershipExpirationCommand,
            count=1,
        )
        self.assertFalse(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())

        from post_office.models import Email

        self.assertTrue(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_dry_run_does_not_remove_delete_or_email(self) -> None:
        ensure_membership_type("individual")

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "fasTimezone": ["UTC"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            expired_at = timezone.now() - datetime.timedelta(days=1)
            create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expired_at,
            )

            self.assertTrue(
                Membership.objects.filter(target_username="alice", membership_type_id="individual").exists()
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                with patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock:
                    call_command("membership_expired_cleanup", "--dry-run")

        remove_mock.assert_not_called()
        self.assertTrue(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_deletes_row_when_freeipa_user_is_missing(self) -> None:
        ensure_membership_type("individual")

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            expired_at = timezone.now() - datetime.timedelta(days=1)
            create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="missing-user",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expired_at,
            )

        self.assertTrue(
            Membership.objects.filter(target_username="missing-user", membership_type_id="individual").exists()
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=None),
            patch(
                "core.management.commands.membership_expired_cleanup.revoke_membership_group_access",
                autospec=True,
            ) as revoke_mock,
            self.assertLogs("core.management.commands.membership_expired_cleanup", level="INFO") as logs,
        ):
            call_command("membership_expired_cleanup")

        revoke_mock.assert_not_called()
        self.assertFalse(
            Membership.objects.filter(target_username="missing-user", membership_type_id="individual").exists()
        )
        self.assertTrue(
            any("Removed 1 membership(s)" in line for line in logs.output),
            f"Expected a cleanup summary log, got: {logs.output}",
        )

    def _expired_alice(self) -> tuple[Membership, MembershipRequest]:
        """A lapsed individual membership with the approved request that granted it."""
        individual = ensure_membership_type("individual")
        expires_at = datetime.datetime(2025, 12, 31, 12, tzinfo=datetime.UTC)
        approval = create_approved_membership_request(
            actor_username="reviewer",
            membership_type=individual,
            decided_at=expires_at - datetime.timedelta(days=365),
            target_username="alice",
        )
        create_membership_log_with_side_effects(
            actor_username="reviewer",
            target_username="alice",
            membership_type_id="individual",
            action=MembershipLog.Action.approved,
            expires_at=expires_at,
            membership_request=approval,
        )
        return Membership.objects.get(target_username="alice"), approval

    def _run_cleanup(self, *args: str, user: FreeIPAUser | None) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with (
            patch("django.utils.timezone.now", return_value=frozen_now),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=user),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True),
        ):
            call_command("membership_expired_cleanup", *args)

    def test_expiry_is_logged_and_noted_for_the_committee(self) -> None:
        membership, approval = self._expired_alice()
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})

        self._run_cleanup(user=alice)

        self.assertFalse(Membership.objects.filter(pk=membership.pk).exists())
        [log] = MembershipLog.objects.filter(action=MembershipLog.Action.expired)
        self.assertEqual(
            (log.target_username, log.membership_type_id, log.expires_at, log.membership_request_id),
            ("alice", "individual", membership.expires_at, approval.pk),
        )
        [note] = approval.notes.filter(action__type="expired")
        self.assertEqual(note.action["expires_at"], membership.expires_at.isoformat())

    def test_expiry_of_a_user_missing_from_freeipa_is_logged(self) -> None:
        membership, _approval = self._expired_alice()

        self._run_cleanup(user=None)

        self.assertFalse(Membership.objects.filter(pk=membership.pk).exists())
        self.assertEqual(MembershipLog.objects.filter(action=MembershipLog.Action.expired).count(), 1)

    def test_sponsorship_expiry_is_logged(self) -> None:
        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        org = Organization.objects.create(name="Acme", representative="rep1")
        expires_at = datetime.datetime(2025, 12, 31, 12, tzinfo=datetime.UTC)
        Membership.objects.create(target_organization=org, membership_type=gold, expires_at=expires_at)
        rep = FreeIPAUser("rep1", {"uid": ["rep1"], "mail": ["rep1@example.com"], "memberof_group": []})

        self._run_cleanup(user=rep)

        self.assertFalse(Membership.objects.filter(target_organization=org).exists())
        [log] = MembershipLog.objects.filter(action=MembershipLog.Action.expired)
        self.assertEqual((log.target_organization, log.membership_type_id, log.expires_at), (org, "gold", expires_at))

    def test_command_keeps_row_and_counts_failure_when_freeipa_lookup_fails(self) -> None:
        ensure_membership_type("individual")
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            for username in ("alice", "bob"):
                create_membership_log_with_side_effects(
                    actor_username="reviewer",
                    target_username=username,
                    membership_type_id="individual",
                    action=MembershipLog.Action.approved,
                    expires_at=timezone.now() - datetime.timedelta(days=1),
                )

        # A timeout on one member must not delete their row, and must not stop the run for the next one.
        bob = FreeIPAUser("bob", {"uid": ["bob"], "mail": ["bob@example.com"], "fasTimezone": ["UTC"]})

        def fake_get(username: str, **_kwargs: object) -> FreeIPAUser:
            if username == "alice":
                raise requests.exceptions.Timeout("read timed out")
            return bob

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=fake_get),
            patch(
                "core.management.commands.membership_expired_cleanup.revoke_membership_group_access",
                return_value=True,
            ),
            self.assertLogs("core.management.commands.membership_expired_cleanup", level="INFO") as logs,
            # Exits non-zero, after the whole run, so the scheduler reports the failure.
            self.assertRaises(CommandError),
        ):
            call_command("membership_expired_cleanup")

        self.assertTrue(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())
        self.assertFalse(Membership.objects.filter(target_username="bob", membership_type_id="individual").exists())
        self.assertTrue(
            any("Removed 1 membership(s)" in line and "failed 1." in line for line in logs.output),
            f"Expected one removal and one failure in the summary, got: {logs.output}",
        )

    def test_command_skips_user_cleanup_when_same_category_request_is_pending(self) -> None:
        ensure_membership_type("individual")
        MembershipType.objects.update_or_create(
            code="associate",
            defaults={
                "name": "Associate",
                "group_cn": "almalinux-associate",
                "category_id": "individual",
                "sort_order": 1,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "fasTimezone": ["UTC"],
                "memberof_group": ["almalinux-individual"],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            expired_at = timezone.now() - datetime.timedelta(days=1)
            create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expired_at,
            )
            MembershipRequest.objects.create(
                requested_username="alice",
                membership_type_id="associate",
                status=MembershipRequest.Status.pending,
            )

            with (
                patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
                patch(
                    "core.management.commands.membership_expired_cleanup.revoke_membership_group_access",
                    autospec=True,
                ) as revoke_mock,
                patch(
                    "core.management.commands.membership_expired_cleanup.send_membership_notification",
                    autospec=True,
                ) as send_membership_notification_mock,
                patch("core.signals.membership_expired.send", autospec=True) as membership_expired_send_mock,
            ):
                call_command("membership_expired_cleanup")
                call_command("membership_expired_cleanup")

        self.assertTrue(
            Membership.objects.filter(target_username="alice", membership_type_id="individual").exists()
        )
        membership = Membership.objects.get(target_username="alice", membership_type_id="individual")
        # The hold is computed, so repeated runs never move the real term end.
        self.assertEqual(membership.expires_at, expired_at)
        self.assertTrue(
            Membership.objects.active(at=frozen_now).filter(
                target_username="alice",
                membership_type_id="individual",
            ).exists()
        )
        revoke_mock.assert_not_called()
        send_membership_notification_mock.assert_not_called()
        membership_expired_send_mock.assert_not_called()

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_removes_org_sponsorship_and_sends_email(self) -> None:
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

        EmailTemplate.objects.filter(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME
        ).delete()
        EmailTemplate.objects.create(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            subject="Your AlmaLinux sponsorship has expired",
            content="Sponsorship for {{ organization_name }} has expired.",
            html_content="<p>Sponsorship for {{ organization_name }} has expired.</p>",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        org = Organization.objects.create(
            name="Acme",
            representative="rep1",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=membership_type,
            expires_at=frozen_now - datetime.timedelta(days=1),
        )

        rep = FreeIPAUser(
            "rep1",
            {
                "uid": ["rep1"],
                "mail": ["rep1@example.com"],
                "fasTimezone": ["America/New_York"],
                "memberof_group": ["almalinux-gold"],
            },
        )

        contexts = record_template_contexts(self)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep):
                with patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock:
                    call_command("membership_expired_cleanup")

        remove_mock.assert_called_once()
        self.assertFalse(Membership.objects.filter(target_organization=org).exists())

        from post_office.models import Email

        request_path = reverse("organization-membership-request", kwargs={"organization_id": org.pk})
        base = normalize_public_base_url(settings.PUBLIC_BASE_URL)
        expected_extend_url = f"{base}{request_path}?membership_type=gold" if base else f"{request_path}?membership_type=gold"

        self.assertTrue(
            Email.objects.filter(
                to="rep1@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__organization_id=org.pk,
                context__membership_type_code="gold",
            ).exists()
        )

        email = Email.objects.filter(
            to="rep1@example.com",
            context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
        ).latest("created")
        [ctx] = contexts[settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME]
        self.assertEqual(ctx["extend_url"], expected_extend_url)
        self.assertTrue(str(ctx.get("expires_at") or "").endswith("(America/New_York)"))
        self.assertEqual(email.cc, [settings.MEMBERSHIP_COMMITTEE_EMAIL])
        self.assertEqual((email.headers or {}).get("Reply-To"), settings.MEMBERSHIP_COMMITTEE_EMAIL)

    def test_dry_run_does_not_remove_org_sponsorship_or_email(self) -> None:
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

        EmailTemplate.objects.filter(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME
        ).delete()
        EmailTemplate.objects.create(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            subject="Your AlmaLinux sponsorship has expired",
            content="Sponsorship for {{ organization_name }} has expired.",
            html_content="<p>Sponsorship for {{ organization_name }} has expired.</p>",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        org = Organization.objects.create(
            name="Acme",
            representative="rep1",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=membership_type,
            expires_at=frozen_now - datetime.timedelta(days=1),
        )

        rep = FreeIPAUser(
            "rep1",
            {
                "uid": ["rep1"],
                "mail": ["rep1@example.com"],
                "memberof_group": ["almalinux-gold"],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep):
                with patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock:
                    call_command("membership_expired_cleanup", "--dry-run")

        remove_mock.assert_not_called()
        self.assertTrue(Membership.objects.filter(target_organization=org).exists())

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="rep1@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__organization_id=org.pk,
                context__membership_type_code="gold",
            ).exists()
        )

    def test_command_skips_org_cleanup_when_same_category_request_is_on_hold(self) -> None:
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

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        org = Organization.objects.create(
            name="Acme",
            representative="rep1",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=membership_type,
            expires_at=frozen_now - datetime.timedelta(days=1),
        )
        MembershipRequest.objects.create(
            requested_organization=org,
            membership_type_id="silver",
            status=MembershipRequest.Status.on_hold,
        )

        rep = FreeIPAUser(
            "rep1",
            {
                "uid": ["rep1"],
                "mail": ["rep1@example.com"],
                "memberof_group": ["almalinux-gold"],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with (
                patch("core.freeipa.user.FreeIPAUser.get", return_value=rep),
                patch(
                    "core.management.commands.membership_expired_cleanup.revoke_membership_group_access",
                    autospec=True,
                ) as remove_rep_from_group_mock,
                patch(
                    "core.management.commands.membership_expired_cleanup.send_membership_notification",
                    autospec=True,
                ) as send_membership_notification_mock,
                patch("core.signals.membership_expired.send", autospec=True) as membership_expired_send_mock,
            ):
                call_command("membership_expired_cleanup")

        self.assertTrue(Membership.objects.filter(target_organization=org, membership_type=membership_type).exists())
        sponsorship = Membership.objects.get(target_organization=org, membership_type=membership_type)
        self.assertEqual(sponsorship.expires_at, frozen_now - datetime.timedelta(days=1))
        self.assertTrue(
            Membership.objects.active(at=frozen_now).filter(
                target_organization=org,
                membership_type=membership_type,
            ).exists()
        )
        remove_rep_from_group_mock.assert_not_called()
        send_membership_notification_mock.assert_not_called()
        membership_expired_send_mock.assert_not_called()

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="rep1@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__organization_id=org.pk,
                context__membership_type_code="gold",
            ).exists()
        )

    def test_command_skips_user_cleanup_when_freeipa_removal_fails(self) -> None:
        ensure_membership_type("individual")

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "fasTimezone": ["UTC"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            expired_at = timezone.now() - datetime.timedelta(days=1)
            create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expired_at,
            )

            self.assertTrue(
                Membership.objects.filter(target_username="alice", membership_type_id="individual").exists()
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                with patch(
                    "core.management.commands.membership_expired_cleanup.revoke_membership_group_access",
                    return_value=False,
                ), self.assertRaises(CommandError):
                    call_command("membership_expired_cleanup")

        self.assertTrue(Membership.objects.filter(target_username="alice", membership_type_id="individual").exists())

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_skips_org_cleanup_when_freeipa_removal_fails(self) -> None:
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

        EmailTemplate.objects.filter(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME
        ).delete()
        EmailTemplate.objects.create(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            subject="Your AlmaLinux sponsorship has expired",
            content="Sponsorship for {{ organization_name }} has expired.",
            html_content="<p>Sponsorship for {{ organization_name }} has expired.</p>",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        org = Organization.objects.create(
            name="Fail Org",
            representative="rep1",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=membership_type,
            expires_at=frozen_now - datetime.timedelta(days=1),
        )

        rep = FreeIPAUser(
            "rep1",
            {
                "uid": ["rep1"],
                "mail": ["rep1@example.com"],
                "memberof_group": ["almalinux-gold"],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep):
                with patch(
                    "core.management.commands.membership_expired_cleanup.revoke_membership_group_access",
                    return_value=False,
                ), self.assertRaises(CommandError):
                    call_command("membership_expired_cleanup")

        self.assertTrue(Membership.objects.filter(target_organization=org).exists())

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="rep1@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__organization_id=org.pk,
                context__membership_type_code="gold",
            ).exists()
        )

    def test_command_warns_and_continues_when_recipient_lookup_fails_and_no_fallback(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor",
                "group_cn": "",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        org = Organization.objects.create(
            name="No Contact Org",
            representative="rep-no-email",
            business_contact_email="",
            pr_marketing_contact_email="",
            technical_contact_email="",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type=membership_type,
            expires_at=frozen_now - datetime.timedelta(days=1),
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with (
                self.assertLogs("core.membership_notifications", level="WARNING") as logs,
                patch("core.freeipa.user.FreeIPAUser.get", side_effect=RuntimeError("ipa down")),
            ):
                call_command("membership_expired_cleanup")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__organization_id=org.pk,
                context__membership_type_code="gold",
            ).exists()
        )
        self.assertTrue(
            any(f"No notification recipient resolved for organization id={org.pk}" in line for line in logs.output),
            f"Expected a warning about the missing recipient, got: {logs.output}",
        )


class MembershipExpiredCleanupRetryTests(TestCase):
    """Lapsed memberships through the real FreeIPA removal and mail queue."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()
        ensure_membership_type("individual")
        self.gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        self.organization = Organization.objects.create(name="Acme", representative="rep1")
        lapsed = timezone.now() - datetime.timedelta(days=1)
        Membership.objects.create(target_username="alice", membership_type_id="individual", expires_at=lapsed)
        Membership.objects.create(target_organization=self.organization, membership_type=self.gold, expires_at=lapsed)

    def test_a_failed_removal_is_finished_by_the_next_run_with_one_email_each(self) -> None:
        alice = make_freeipa_user("alice", email="alice@example.com", groups=["almalinux-individual"])
        rep = make_freeipa_user("rep1", email="rep1@example.com", groups=["almalinux-gold"])

        with patch_freeipa_users(alice, rep):
            with (
                patch.object(FreeIPAUser, "remove_from_group", side_effect=RuntimeError("FreeIPA is down")),
                self.assertRaisesMessage(CommandError, "2 cleanup(s) failed"),
            ):
                call_command("membership_expired_cleanup")
            self.assertEqual(Membership.objects.count(), 2)
            self.assertFalse(Email.objects.exists())

            with patch.object(FreeIPAUser, "remove_from_group"):
                call_command("membership_expired_cleanup")
                call_command("membership_expired_cleanup")

        self.assertFalse(Membership.objects.exists())
        self.assertEqual(
            sorted(address for email in Email.objects.all() for address in email.to),
            ["alice@example.com", "rep1@example.com"],
        )

    def test_an_address_the_mailer_refuses_ends_that_membership_and_stops_nobody_else(self) -> None:
        lapsed = timezone.now() - datetime.timedelta(days=1)
        Membership.objects.create(target_username="bob", membership_type_id="individual", expires_at=lapsed)
        other = Organization.objects.create(name="Beta", representative="rep2")
        Membership.objects.create(target_organization=other, membership_type=self.gold, expires_at=lapsed)
        users = [
            # A name without a dot is a valid address in FreeIPA, and post_office refuses it.
            make_freeipa_user("alice", email="alice@intranet", groups=["almalinux-individual"]),
            make_freeipa_user("bob", email="bob@example.com", groups=["almalinux-individual"]),
            make_freeipa_user("rep1", email="rep1@intranet", groups=["almalinux-gold"]),
            make_freeipa_user("rep2", email="rep2@example.com", groups=["almalinux-gold"]),
        ]

        with (
            patch_freeipa_users(*users),
            patch.object(FreeIPAUser, "remove_from_group"),
            patch("core.signals.organization_membership_expired.send", autospec=True) as posted,
        ):
            # Whoever runs the command still hears of the two emails that were not sent.
            with self.assertRaisesMessage(CommandError, "2 cleanup(s) failed"):
                call_command("membership_expired_cleanup")
            # Nothing is left for the next run to trip over.
            call_command("membership_expired_cleanup")

        self.assertFalse(Membership.objects.exists())
        self.assertEqual(MembershipLog.objects.filter(action=MembershipLog.Action.expired).count(), 4)
        self.assertEqual(
            sorted(address for email in Email.objects.all() for address in email.to),
            ["bob@example.com", "rep2@example.com"],
        )
        # The committee is told which sponsor has not heard.
        self.assertEqual(
            {
                call.kwargs["membership"].target_organization.name: call.kwargs["sponsor_notified"]
                for call in posted.call_args_list
            },
            {"Acme": False, "Beta": True},
        )

    def test_a_dry_run_with_accounts_gone_from_freeipa_reports_like_a_real_run_and_keeps_every_row(self) -> None:
        # Neither alice nor the representative exists: a user's row would go, a sponsor's is kept for a person.
        with patch_freeipa_users(), self.assertRaisesMessage(CommandError, "1 cleanup(s) failed"):
            call_command("membership_expired_cleanup", "--dry-run")

        self.assertEqual(Membership.objects.count(), 2)
        self.assertFalse(MembershipLog.objects.filter(action=MembershipLog.Action.expired).exists())

    def test_a_member_without_an_address_still_loses_a_lapsed_membership(self) -> None:
        Membership.objects.filter(target_organization=self.organization).delete()
        MembershipType.objects.filter(code="individual").update(group_cn="")

        with patch_freeipa_users(make_freeipa_user("alice")):
            call_command("membership_expired_cleanup", "--dry-run")
            self.assertEqual(Membership.objects.count(), 1)

            call_command("membership_expired_cleanup")

        self.assertFalse(Membership.objects.exists())
        self.assertFalse(Email.objects.exists())

    def test_whoever_renews_while_being_handled_keeps_the_group_and_gets_no_expired_email(self) -> None:
        renewed_until = timezone.now() + datetime.timedelta(days=365)
        for refused in (None, "Insufficient access"):
            with self.subTest(refused=refused), fake_freeipa_client() as freeipa:
                Membership.objects.update(expires_at=timezone.now() - datetime.timedelta(days=1))
                freeipa.add_user("alice", mail=["alice@example.com"])
                freeipa.add_user("rep1", mail=["rep1@example.com"])
                freeipa.add_group("almalinux-individual", members=["alice"])
                freeipa.add_group("almalinux-gold", members=["rep1"])
                if refused:
                    freeipa.failures[("group_add_member", "*")] = refused

                def remove_member_as_the_renewal_lands(
                    cn: str, *, remove_member: Callable[..., object] = freeipa.group_remove_member, **kwargs: object
                ) -> object:
                    Membership.objects.filter(membership_type__group_cn=cn).update(expires_at=renewed_until)
                    return remove_member(cn, **kwargs)

                freeipa.group_remove_member = remove_member_as_the_renewal_lands
                if refused:
                    # Someone has to put them back, so the run must not look fine.
                    with self.assertRaisesMessage(CommandError, "2 cleanup(s) failed"):
                        call_command("membership_expired_cleanup")
                else:
                    call_command("membership_expired_cleanup")
                    self.assertEqual(freeipa.groups["almalinux-individual"]["member_user"], ["alice"])
                    self.assertEqual(freeipa.groups["almalinux-gold"]["member_user"], ["rep1"])

                self.assertEqual(Membership.objects.filter(expires_at=renewed_until).count(), 2)
                self.assertFalse(MembershipLog.objects.filter(action=MembershipLog.Action.expired).exists())
                self.assertFalse(Email.objects.exists())

    def test_a_membership_ended_by_someone_else_while_being_handled_gives_no_group_back(self) -> None:
        with fake_freeipa_client() as freeipa:
            freeipa.add_user("alice", mail=["alice@example.com"])
            freeipa.add_user("rep1", mail=["rep1@example.com"])
            freeipa.add_group("almalinux-individual", members=["alice"])
            freeipa.add_group("almalinux-gold", members=["rep1"])
            remove_member = freeipa.group_remove_member

            def remove_member_as_the_row_goes(cn: str, **kwargs: object) -> object:
                Membership.objects.filter(membership_type__group_cn=cn).delete()
                return remove_member(cn, **kwargs)

            freeipa.group_remove_member = remove_member_as_the_row_goes
            call_command("membership_expired_cleanup")

            self.assertEqual(freeipa.groups["almalinux-individual"]["member_user"], [])
            self.assertEqual(freeipa.groups["almalinux-gold"]["member_user"], [])


class SponsorshipExpiredMattermostTests(TestCase):
    """Each expired sponsorship gets its own post naming the org, including failed cleanups."""

    frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)

    def setUp(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship", defaults={"is_organization": True, "sort_order": 1}
        )
        self.gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold Sponsor", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        EmailTemplate.objects.update_or_create(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            defaults={"subject": "Expired", "content": "Expired", "html_content": "Expired"},
        )
        self.org = Organization.objects.create(name="Acme", representative="rep1")
        Membership.objects.create(
            target_organization=self.org,
            membership_type=self.gold,
            expires_at=self.frozen_now - datetime.timedelta(days=1),
        )
        self.rep = FreeIPAUser(
            "rep1",
            {"uid": ["rep1"], "mail": ["rep1@example.com"], "memberof_group": ["almalinux-gold"]},
        )

    def _run(self, *args: str, revoked: bool = True) -> Mock:
        with (
            patch("django.utils.timezone.now", return_value=self.frozen_now),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self.rep),
            patch(
                "core.management.commands.membership_expired_cleanup.revoke_membership_group_access",
                return_value=revoked,
            ),
            patch("core.signals.organization_membership_expired.send", autospec=True) as send_mock,
        ):
            if revoked:
                call_command("membership_expired_cleanup", *args)
            else:
                with self.assertRaises(CommandError):
                    call_command("membership_expired_cleanup", *args)
        return send_mock

    def _assert_posted(self, send_mock: Mock, *, sponsor_notified: bool, cleanup_failed: bool) -> None:
        send_mock.assert_called_once()
        kwargs = dict(send_mock.call_args.kwargs)
        # The row may be deleted by then, so the post reads the org and type off the in-memory instance.
        membership = kwargs.pop("membership")
        self.assertEqual((membership.target_organization, membership.membership_type), (self.org, self.gold))
        self.assertEqual(
            kwargs,
            {
                "sender": astra_signals.MembershipExpirationCommand,
                "sponsor_notified": sponsor_notified,
                "cleanup_failed": cleanup_failed,
            },
        )

    def test_posts_removed_sponsorship(self) -> None:
        send_mock = self._run()

        self._assert_posted(send_mock, sponsor_notified=True, cleanup_failed=False)
        self.assertFalse(Membership.objects.filter(target_organization=self.org).exists())

    def test_posts_failed_cleanup_every_run_until_it_succeeds(self) -> None:
        send_mock = self._run(revoked=False)

        self._assert_posted(send_mock, sponsor_notified=False, cleanup_failed=True)
        self.assertTrue(Membership.objects.filter(target_organization=self.org).exists())

    def test_does_not_post_on_dry_run(self) -> None:
        self._run("--dry-run").assert_not_called()


class MembershipExpiredCleanupHoldAndRaceTests(TestCase):
    """An open request holds a lapsed membership for as long as it is undecided; rows renewed mid-run survive."""

    frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)

    def setUp(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="individual", defaults={"is_individual": True, "is_organization": False, "sort_order": 0}
        )
        self.individual, _ = MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        self.associate, _ = MembershipType.objects.update_or_create(
            code="associate",
            defaults={"name": "Associate", "group_cn": "almalinux-associate", "category_id": "individual", "enabled": True},
        )
        EmailTemplate.objects.update_or_create(
            name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
            defaults={"subject": "Expired", "content": "Expired", "html_content": "Expired"},
        )
        self.expired_at = self.frozen_now - datetime.timedelta(days=1)

    @staticmethod
    def _freeipa_user(username: str) -> FreeIPAUser:
        return FreeIPAUser(
            username,
            {"uid": [username], "mail": [f"{username}@example.com"], "fasTimezone": ["UTC"], "memberof_group": []},
        )

    def _run(self, *, while_handling_alice=None) -> tuple[Mock, Mock]:
        """Run the command; *while_handling_alice* runs when the FreeIPA lookup reaches alice, mid-run."""

        def get_user(username: str, **kwargs) -> FreeIPAUser:
            if username == "alice" and while_handling_alice is not None:
                while_handling_alice()
            return self._freeipa_user(username)

        with (
            patch("django.utils.timezone.now", return_value=self.frozen_now),
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=get_user),
            patch(
                "core.management.commands.membership_expired_cleanup.revoke_membership_group_access",
                return_value=True,
            ) as revoke_mock,
            patch(
                "core.management.commands.membership_expired_cleanup.send_membership_notification",
                return_value=True,
            ) as email_mock,
        ):
            call_command("membership_expired_cleanup")
        return revoke_mock, email_mock

    def _revoked_usernames(self, revoke_mock: Mock) -> list[str]:
        return [call.args[0].target_username for call in revoke_mock.call_args_list]

    def test_open_request_holds_membership_with_no_time_limit_until_decided(self) -> None:
        long_ago = self.frozen_now - datetime.timedelta(days=400)
        membership = Membership.objects.create(
            target_username="alice", membership_type=self.individual, expires_at=long_ago
        )
        request = MembershipRequest.objects.create(
            requested_username="alice", membership_type=self.associate, status=MembershipRequest.Status.on_hold
        )

        revoke_mock, _ = self._run()

        revoke_mock.assert_not_called()
        membership.refresh_from_db()
        self.assertEqual(membership.expires_at, long_ago)

        request.status = MembershipRequest.Status.rejected
        request.save(update_fields=["status"])
        self._run()

        self.assertFalse(Membership.objects.filter(pk=membership.pk).exists())

    def _two_lapsed_members(self) -> Membership:
        """alice is processed first; returns bob's row, which the tests change while alice is handled."""
        Membership.objects.create(target_username="alice", membership_type=self.individual, expires_at=self.expired_at)
        return Membership.objects.create(target_username="bob", membership_type=self.individual, expires_at=self.expired_at)

    def test_member_renewed_after_the_snapshot_is_not_removed(self) -> None:
        bob = self._two_lapsed_members()
        renewed_until = self.frozen_now + datetime.timedelta(days=365)

        revoke_mock, email_mock = self._run(
            while_handling_alice=lambda: Membership.objects.filter(pk=bob.pk).update(expires_at=renewed_until)
        )

        bob.refresh_from_db()
        self.assertEqual(bob.expires_at, renewed_until)
        self.assertEqual(self._revoked_usernames(revoke_mock), ["alice"])
        self.assertEqual(email_mock.call_count, 1)

    def test_sponsorship_renewed_after_the_snapshot_is_not_removed(self) -> None:
        self._two_lapsed_members()
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship", defaults={"is_organization": True, "sort_order": 1}
        )
        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        organization = Organization.objects.create(name="Acme", representative="rep1")
        sponsorship = Membership.objects.create(
            target_organization=organization, membership_type=gold, expires_at=self.expired_at
        )
        renewed_until = self.frozen_now + datetime.timedelta(days=365)

        revoke_mock, _ = self._run(
            while_handling_alice=lambda: Membership.objects.filter(pk=sponsorship.pk).update(expires_at=renewed_until)
        )

        sponsorship.refresh_from_db()
        self.assertEqual(sponsorship.expires_at, renewed_until)
        self.assertEqual(self._revoked_usernames(revoke_mock), ["alice", "bob"])

    def test_request_opened_after_the_snapshot_holds_the_member(self) -> None:
        bob = self._two_lapsed_members()

        revoke_mock, _ = self._run(
            while_handling_alice=lambda: MembershipRequest.objects.create(
                requested_username="bob", membership_type=self.individual, status=MembershipRequest.Status.pending
            )
        )

        self.assertTrue(Membership.objects.filter(pk=bob.pk, expires_at=self.expired_at).exists())
        self.assertEqual(self._revoked_usernames(revoke_mock), ["alice"])

    def test_tier_change_approved_after_the_snapshot_does_not_abort_the_run(self) -> None:
        bob = self._two_lapsed_members()
        Membership.objects.create(target_username="carol", membership_type=self.individual, expires_at=self.expired_at)

        def change_bobs_tier() -> None:
            # What approving a tier change does: the old row goes and a new one takes its place.
            bob.delete()
            Membership.objects.create(
                target_username="bob",
                membership_type=self.associate,
                expires_at=self.frozen_now + datetime.timedelta(days=365),
            )

        revoke_mock, _ = self._run(while_handling_alice=change_bobs_tier)

        self.assertEqual(
            list(Membership.objects.values_list("target_username", "membership_type_id")), [("bob", "associate")]
        )
        self.assertEqual(self._revoked_usernames(revoke_mock), ["alice", "carol"])
