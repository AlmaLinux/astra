
import datetime
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from post_office.models import EmailTemplate

from core import signals as astra_signals
from core.freeipa.user import FreeIPAUser
from core.membership_log_side_effects import apply_membership_log_side_effects
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)


class MembershipExpirationNotificationsCommandTests(TestCase):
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
            name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME
        ).delete()
        EmailTemplate.objects.create(
            name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
            subject="Membership expiring soon",
            content="Expires soon",
            html_content="<p>Expires soon</p>",
        )
        EmailTemplate.objects.filter(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME
        ).delete()
        EmailTemplate.objects.create(
            name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
            subject="Sponsorship expiring soon",
            content="Sponsorship expires soon",
            html_content="<p>Sponsorship expires soon</p>",
        )

    def _create_membership_log_with_side_effects(self, **kwargs) -> MembershipLog:
        log = MembershipLog.objects.create(**kwargs)
        apply_membership_log_side_effects(log=log)
        return log

    def test_command_sends_expiring_soon_email_on_schedule(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS // 2
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications")

        from post_office.models import Email

        self.assertTrue(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

        email = Email.objects.filter(
            to="alice@example.com",
            context__template_name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
        ).latest("created")
        ctx = dict(email.context or {})
        self.assertIn("first_name", ctx)
        self.assertIn("last_name", ctx)
        self.assertIn("full_name", ctx)
        self.assertNotIn("displayname", ctx)

    def test_command_continues_with_the_next_member_when_a_freeipa_lookup_fails(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        bob = FreeIPAUser("bob", {"uid": ["bob"], "givenname": ["Bob"], "sn": ["User"], "mail": ["bob@example.com"]})

        def fake_get(username: str, **_kwargs: object) -> FreeIPAUser:
            if username == "alice":
                raise requests.exceptions.Timeout("read timed out")
            return bob

        with patch("django.utils.timezone.now", return_value=frozen_now):
            expires_on_utc = timezone.now().astimezone(datetime.UTC).date() + datetime.timedelta(
                days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS // 2
            )
            for username in ("alice", "bob"):
                self._create_membership_log_with_side_effects(
                    actor_username="reviewer",
                    target_username=username,
                    membership_type_id="individual",
                    action=MembershipLog.Action.approved,
                    expires_at=datetime.datetime.combine(expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC),
                )

            with (
                patch("core.freeipa.user.FreeIPAUser.get", side_effect=fake_get),
                self.assertLogs("core.management.commands.membership_expiration_notifications", level="INFO") as logs,
            ):
                call_command("membership_expiration_notifications")

        from post_office.models import Email

        self.assertTrue(Email.objects.filter(to="bob@example.com").exists())
        self.assertTrue(
            any("failed 1." in line for line in logs.output),
            f"Expected the failed lookup in the summary, got: {logs.output}",
        )

    def test_dry_run_does_not_queue_expiring_soon_email(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS // 2
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications", "--dry-run")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_leaves_expiry_alone_when_expiring_tomorrow_and_active_request_exists_for_same_type(
        self,
    ) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = 1
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )
            MembershipRequest.objects.create(
                requested_username="alice",
                membership_type_id="individual",
                status=MembershipRequest.Status.pending,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications")

        membership = Membership.objects.get(target_username="alice", membership_type_id="individual")
        self.assertEqual(membership.expires_at, expires_at_utc)

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_skips_expiring_soon_email_when_on_hold_request_exists_for_same_type(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS // 2
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )
            MembershipRequest.objects.create(
                requested_username="alice",
                membership_type_id="individual",
                status=MembershipRequest.Status.on_hold,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_leaves_expiry_alone_when_expiring_tomorrow_and_active_request_exists_for_different_type_in_same_category(
        self,
    ) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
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
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = 1
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )
            MembershipRequest.objects.create(
                requested_username="alice",
                membership_type_id="associate",
                status=MembershipRequest.Status.pending,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications")

        membership = Membership.objects.get(target_username="alice", membership_type_id="individual")
        self.assertEqual(membership.expires_at, expires_at_utc)

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_sends_expiring_soon_email_when_active_request_is_for_different_category(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={
                "is_organization": True,
                "sort_order": 2,
            },
        )
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror-sponsor",
            defaults={
                "name": "Mirror Sponsor",
                "group_cn": "almalinux-mirror-sponsor",
                "category_id": "mirror",
                "sort_order": 2,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = 1
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )
            MembershipRequest.objects.create(
                requested_username="alice",
                membership_type_id="mirror-sponsor",
                status=MembershipRequest.Status.pending,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications")

        membership = Membership.objects.get(target_username="alice", membership_type_id="individual")
        self.assertEqual(membership.expires_at, expires_at_utc)

        from post_office.models import Email

        self.assertTrue(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_does_not_send_expired_email_for_expired_memberships(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_on_utc = today_utc - datetime.timedelta(days=1)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications")

        from post_office.models import Email

        self.assertTrue(
            Membership.objects.filter(target_username="alice", membership_type_id="individual").exists()
        )
        self.assertFalse(
            Email.objects.filter(
                to="alice@example.com",
                context__template_name=settings.MEMBERSHIP_EXPIRED_EMAIL_TEMPLATE_NAME,
                context__membership_type_code="individual",
            ).exists()
        )

    def test_command_does_not_send_twice_same_day_without_force(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        from post_office.models import Email

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications")
                first_count = Email.objects.count()
                with patch("core.signals.membership_expiring_soon.send", autospec=True) as send_mock:
                    call_command("membership_expiration_notifications")
                second_count = Email.objects.count()

        self.assertEqual(first_count, second_count)
        send_mock.assert_not_called()

    def test_force_sends_even_if_already_sent_today(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        from post_office.models import Email

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            self._create_membership_log_with_side_effects(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
                expires_at=expires_at_utc,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
                call_command("membership_expiration_notifications")
                first_count = Email.objects.count()
                call_command("membership_expiration_notifications", "--force")
                second_count = Email.objects.count()

        self.assertEqual(first_count + 1, second_count)

    def test_command_sends_org_sponsorship_expiring_soon_email_with_cc(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        rep_user = FreeIPAUser(
            "org-rep",
            {
                "uid": ["org-rep"],
                "givenname": ["Org"],
                "sn": ["Rep"],
                "mail": ["rep@example.com"],
                "fasTimezone": ["America/New_York"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS // 2
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user):
                call_command("membership_expiration_notifications")

        from post_office.models import Email

        email = Email.objects.filter(
            to="rep@example.com",
            context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
        ).latest("created")

        ctx = dict(email.context or {})
        self.assertEqual(ctx.get("organization_id"), organization.id)
        self.assertEqual(ctx.get("membership_type_code"), membership_type.code)
        self.assertTrue(str(ctx.get("expires_at") or "").endswith("(America/New_York)"))
        self.assertEqual(email.cc, [settings.MEMBERSHIP_COMMITTEE_EMAIL])
        self.assertEqual((email.headers or {}).get("Reply-To"), settings.MEMBERSHIP_COMMITTEE_EMAIL)
        self.assertIn("/organization/", ctx.get("extend_url", ""))

    def test_command_leaves_org_sponsorship_expiry_alone_when_expiring_tomorrow_and_active_request_exists_for_same_type(
        self,
    ) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        rep_user = FreeIPAUser(
            "org-rep",
            {
                "uid": ["org-rep"],
                "givenname": ["Org"],
                "sn": ["Rep"],
                "mail": ["rep@example.com"],
                "fasTimezone": ["America/New_York"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_on_utc = today_utc + datetime.timedelta(days=1)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )
            MembershipRequest.objects.create(
                requested_organization=organization,
                membership_type=membership_type,
                status=MembershipRequest.Status.pending,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user):
                call_command("membership_expiration_notifications")

        sponsorship = Membership.objects.get(
            target_organization=organization,
            membership_type=membership_type,
        )
        self.assertEqual(sponsorship.expires_at, expires_at_utc)

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="rep@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__organization_id=organization.pk,
                context__membership_type_code=membership_type.code,
            ).exists()
        )

    def test_command_skips_org_sponsorship_expiring_soon_email_when_on_hold_request_exists_for_same_type(
        self,
    ) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        rep_user = FreeIPAUser(
            "org-rep",
            {
                "uid": ["org-rep"],
                "givenname": ["Org"],
                "sn": ["Rep"],
                "mail": ["rep@example.com"],
                "fasTimezone": ["America/New_York"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS // 2
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )
            MembershipRequest.objects.create(
                requested_organization=organization,
                membership_type=membership_type,
                status=MembershipRequest.Status.on_hold,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user):
                call_command("membership_expiration_notifications")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="rep@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__organization_id=organization.pk,
                context__membership_type_code=membership_type.code,
            ).exists()
        )

    def test_command_leaves_org_sponsorship_expiry_alone_when_expiring_tomorrow_and_active_request_exists_for_different_type_in_same_category(
        self,
    ) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="partner",
            defaults={
                "name": "Partner",
                "group_cn": "almalinux-partner",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        rep_user = FreeIPAUser(
            "org-rep",
            {
                "uid": ["org-rep"],
                "givenname": ["Org"],
                "sn": ["Rep"],
                "mail": ["rep@example.com"],
                "fasTimezone": ["America/New_York"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_on_utc = today_utc + datetime.timedelta(days=1)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )
            MembershipRequest.objects.create(
                requested_organization=organization,
                membership_type_id="partner",
                status=MembershipRequest.Status.pending,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user):
                call_command("membership_expiration_notifications")

        sponsorship = Membership.objects.get(
            target_organization=organization,
            membership_type=membership_type,
        )
        self.assertEqual(sponsorship.expires_at, expires_at_utc)

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                to="rep@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__organization_id=organization.pk,
                context__membership_type_code=membership_type.code,
            ).exists()
        )

    def test_command_sends_org_sponsorship_expiring_soon_email_when_active_request_is_for_different_category(
        self,
    ) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={
                "is_organization": True,
                "sort_order": 2,
            },
        )
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror-sponsor",
            defaults={
                "name": "Mirror Sponsor",
                "group_cn": "almalinux-mirror-sponsor",
                "category_id": "mirror",
                "sort_order": 2,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        rep_user = FreeIPAUser(
            "org-rep",
            {
                "uid": ["org-rep"],
                "givenname": ["Org"],
                "sn": ["Rep"],
                "mail": ["rep@example.com"],
                "fasTimezone": ["America/New_York"],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_on_utc = today_utc + datetime.timedelta(days=1)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )
            MembershipRequest.objects.create(
                requested_organization=organization,
                membership_type_id="mirror-sponsor",
                status=MembershipRequest.Status.pending,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user):
                call_command("membership_expiration_notifications")

        sponsorship = Membership.objects.get(
            target_organization=organization,
            membership_type=membership_type,
        )
        self.assertEqual(sponsorship.expires_at, expires_at_utc)

        from post_office.models import Email

        self.assertTrue(
            Email.objects.filter(
                to="rep@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__organization_id=organization.pk,
                context__membership_type_code=membership_type.code,
            ).exists()
        )

    def test_command_dedupes_org_sponsorship_warnings_without_force(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        rep_user = FreeIPAUser(
            "org-rep",
            {
                "uid": ["org-rep"],
                "mail": ["rep@example.com"],
                "memberof_group": [],
            },
        )

        from post_office.models import Email

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user):
                call_command("membership_expiration_notifications")
                first_count = Email.objects.count()
                call_command("membership_expiration_notifications")
                second_count = Email.objects.count()

        self.assertEqual(first_count, second_count)

    def test_command_force_sends_org_sponsorship_warning_again(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        rep_user = FreeIPAUser(
            "org-rep",
            {
                "uid": ["org-rep"],
                "mail": ["rep@example.com"],
                "memberof_group": [],
            },
        )

        from post_office.models import Email

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )

            with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user):
                call_command("membership_expiration_notifications")
                first_count = Email.objects.count()
                call_command("membership_expiration_notifications", "--force")
                second_count = Email.objects.count()

        self.assertEqual(first_count + 1, second_count)

    def test_command_falls_back_to_primary_contact_when_representative_email_missing(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="No Rep Email Org",
            representative="org-rep-no-email",
            business_contact_email="fallback@example.com",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        rep_user = FreeIPAUser(
            "org-rep-no-email",
            {
                "uid": ["org-rep-no-email"],
                "mail": [""],
                "memberof_group": [],
            },
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS // 2
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )

            with self.assertLogs(
                "core.management.commands.membership_expiration_notifications",
                level="INFO",
            ) as logs:
                with patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user):
                    call_command("membership_expiration_notifications")

        from post_office.models import Email

        self.assertTrue(
            Email.objects.filter(
                to="fallback@example.com",
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__organization_id=organization.pk,
                context__membership_type_code="sponsor",
            ).exists()
        )
        self.assertTrue(
            any("fallback@example.com" in line for line in logs.output),
            f"Expected a log entry mentioning the fallback recipient, got: {logs.output}",
        )

    def test_command_warns_and_continues_when_representative_lookup_fails_and_no_fallback(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={
                "name": "Sponsor",
                "group_cn": "almalinux-sponsor",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        organization = Organization.objects.create(
            name="No Contact Org",
            representative="org-rep",
            business_contact_email="",
            pr_marketing_contact_email="",
            technical_contact_email="",
        )

        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            today_utc = timezone.now().astimezone(datetime.UTC).date()
            expires_in_days = settings.MEMBERSHIP_EXPIRING_SOON_DAYS // 2
            expires_on_utc = today_utc + datetime.timedelta(days=expires_in_days)
            expires_at_utc = datetime.datetime.combine(
                expires_on_utc, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )

            Membership.objects.create(
                target_organization=organization,
                membership_type=membership_type,
                expires_at=expires_at_utc,
            )

            with self.assertLogs("core.membership_notifications", level="WARNING") as logs:
                with patch("core.freeipa.user.FreeIPAUser.get", side_effect=RuntimeError("ipa down")):
                    call_command("membership_expiration_notifications")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                context__template_name=settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
                context__organization_id=organization.pk,
                context__membership_type_code="sponsor",
            ).exists()
        )
        self.assertTrue(
            any(
                f"No notification recipient resolved for organization id={organization.pk}" in line
                for line in logs.output
            ),
            f"Expected a warning about the missing recipient, got: {logs.output}",
        )


class SponsorshipExpiringSoonMattermostTests(TestCase):
    """Each expiring sponsorship gets its own post naming the org, on every reminder day."""

    frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)

    def setUp(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="individual", defaults={"is_individual": True, "is_organization": False, "sort_order": 0}
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship", defaults={"is_organization": True, "sort_order": 1}
        )
        self.sponsor_type, _ = MembershipType.objects.update_or_create(
            code="sponsor",
            defaults={"name": "Sponsor", "group_cn": "almalinux-sponsor", "category_id": "sponsorship", "enabled": True},
        )
        for template_name in (
            settings.MEMBERSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
            settings.ORGANIZATION_SPONSORSHIP_EXPIRING_SOON_EMAIL_TEMPLATE_NAME,
        ):
            EmailTemplate.objects.update_or_create(
                name=template_name, defaults={"subject": "Expiring", "content": "Expiring", "html_content": "Expiring"}
            )
        self.rep_user = FreeIPAUser(
            "org-rep",
            {"uid": ["org-rep"], "mail": ["rep@example.com"], "memberof_group": []},
        )

    def _expires_in(self, days: int) -> datetime.datetime:
        expires_on = self.frozen_now.date() + datetime.timedelta(days=days)
        return datetime.datetime.combine(expires_on, datetime.time(23, 59, 59), tzinfo=datetime.UTC)

    def _run(self, *args: str, rep_user: FreeIPAUser | None) -> Mock:
        with (
            patch("django.utils.timezone.now", return_value=self.frozen_now),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=rep_user),
            patch("core.signals.organization_membership_expiring_soon.send", autospec=True) as send_mock,
        ):
            call_command("membership_expiration_notifications", *args)
        return send_mock

    def test_posts_each_sponsorship_on_a_reminder_day(self) -> None:
        organization = Organization.objects.create(name="Acme", representative="org-rep")
        sponsorship = Membership.objects.create(
            target_organization=organization, membership_type=self.sponsor_type, expires_at=self._expires_in(11)
        )

        send_mock = self._run(rep_user=self.rep_user)

        send_mock.assert_called_once_with(
            sender=astra_signals.MembershipExpirationCommand,
            membership=sponsorship,
            days=11,
            sponsor_notified=True,
        )

    def test_posts_sponsorship_nobody_could_be_emailed_as_not_notified(self) -> None:
        organization = Organization.objects.create(name="No Contact Org", representative="org-rep")
        sponsorship = Membership.objects.create(
            target_organization=organization, membership_type=self.sponsor_type, expires_at=self._expires_in(1)
        )

        with self.assertLogs("core.membership_notifications", level="WARNING"):
            send_mock = self._run(rep_user=None)

        send_mock.assert_called_once_with(
            sender=astra_signals.MembershipExpirationCommand,
            membership=sponsorship,
            days=1,
            sponsor_notified=False,
        )

    def test_does_not_post_off_schedule_with_open_request_for_users_or_on_dry_run(self) -> None:
        off_schedule = Organization.objects.create(name="Off Schedule", representative="off-schedule-rep")
        Membership.objects.create(
            target_organization=off_schedule, membership_type=self.sponsor_type, expires_at=self._expires_in(30)
        )
        # Renewals in progress belong to the weekly digest instead.
        renewing = Organization.objects.create(name="Renewing", representative="renewing-rep")
        Membership.objects.create(
            target_organization=renewing, membership_type=self.sponsor_type, expires_at=self._expires_in(11)
        )
        MembershipRequest.objects.create(
            requested_organization=renewing, membership_type=self.sponsor_type, status=MembershipRequest.Status.pending
        )
        individual_type, _ = MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        Membership.objects.create(target_username="alice", membership_type=individual_type, expires_at=self._expires_in(11))

        self._run(rep_user=self.rep_user).assert_not_called()

        Membership.objects.filter(target_organization=off_schedule).update(expires_at=self._expires_in(11))
        self._run("--dry-run", rep_user=self.rep_user).assert_not_called()
