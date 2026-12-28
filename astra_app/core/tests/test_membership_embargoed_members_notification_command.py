
import datetime
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, Membership, MembershipType, MembershipTypeCategory
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.utils_test_data import (
    ensure_membership_type,
    grant_permission,
    patch_freeipa_users,
    record_template_contexts,
)


class MembershipEmbargoedMembersNotificationCommandTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        from post_office.models import EmailTemplate

        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        EmailTemplate.objects.update_or_create(
            name=settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME,
            defaults={
                "subject": "Embargoed members",
                "content": "Count: {{ embargoed_count }}",
                "html_content": "<p>Count: {{ embargoed_count }}</p>",
            },
        )

    def _create_membership_type(self) -> MembershipType:
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={
                "name": "Individual",
                "is_individual": True,
                "is_organization": False,
                "sort_order": 0,
            },
        )
        membership_type = ensure_membership_type("individual")
        return membership_type

    def _country_attr_data(self, code: str) -> dict[str, list[str]]:
        country_attr = settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR
        return {country_attr: [code]}

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU"])
    def test_command_sends_email_with_embargoed_members(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        membership_type = self._create_membership_type()

        Membership.objects.create(
            target_username="member1",
            membership_type=membership_type,
            expires_at=frozen_now + datetime.timedelta(days=10),
        )

        committee_group = FreeIPAGroup(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            {"member_user": ["alice", "bob"]},
        )

        member1 = FreeIPAUser(
            "member1",
            {
                "uid": ["member1"],
                "mail": ["member1@example.com"],
                "displayname": ["Member One"],
                **self._country_attr_data("RU"),
            },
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
                "core.management.commands.membership_embargoed_members",
                level="INFO",
            ) as logs:
                with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                    with patch("core.freeipa.user.FreeIPAUser.all", return_value=[member1, alice, bob]):
                        with patch_freeipa_users(member1, alice, bob):
                            call_command("membership_embargoed_members")

        from post_office.models import Email

        email = Email.objects.filter(
            context__template_name=settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME
        ).first()
        self.assertIsNotNone(email)
        assert email is not None
        self.assertIn("alice@example.com", email.to)
        self.assertIn("bob@example.com", email.to)
        [ctx] = contexts[settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME]
        self.assertEqual(ctx.get("embargoed_count"), 1)
        self.assertEqual(len(ctx.get("embargoed_members") or []), 1)
        self.assertIn("RU", str(ctx.get("embargoed_members")))
        self.assertTrue(
            any("Queued 1 email" in line for line in logs.output),
            f"Expected a summary log, got: {logs.output}",
        )

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU", "IR"])
    def test_command_sends_email_with_two_embargoed_members(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        membership_type = self._create_membership_type()

        Membership.objects.create(
            target_username="member1",
            membership_type=membership_type,
            expires_at=frozen_now + datetime.timedelta(days=10),
        )
        Membership.objects.create(
            target_username="member2",
            membership_type=membership_type,
            expires_at=frozen_now + datetime.timedelta(days=10),
        )

        committee_group = FreeIPAGroup(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            {"member_user": ["alice"]},
        )

        member1 = FreeIPAUser(
            "member1",
            {
                "uid": ["member1"],
                "mail": ["member1@example.com"],
                "displayname": ["Member One"],
                **self._country_attr_data("RU"),
            },
        )
        member2 = FreeIPAUser(
            "member2",
            {
                "uid": ["member2"],
                "mail": ["member2@example.com"],
                "displayname": ["Member Two"],
                **self._country_attr_data("IR"),
            },
        )
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        contexts = record_template_contexts(self)
        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch("core.freeipa.user.FreeIPAUser.all", return_value=[member1, member2, alice]):
                    with patch_freeipa_users(member1, member2, alice):
                        call_command("membership_embargoed_members")

        [ctx] = contexts[settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME]
        self.assertEqual(ctx.get("embargoed_count"), 2)
        members = list(ctx.get("embargoed_members") or [])
        self.assertEqual(len(members), 2)
        codes = {m.get("country_code") for m in members}
        self.assertEqual(codes, {"RU", "IR"})

    def test_digest_lists_each_active_member_once_and_needs_configured_countries(self) -> None:
        now = timezone.now()
        membership_type = self._create_membership_type()
        MembershipTypeCategory.objects.update_or_create(pk="mirror", defaults={"is_individual": True})
        other_type = ensure_membership_type("mirror")
        for username, held_type, days in (
            ("twice", membership_type, 10),
            ("twice", other_type, 10),
            ("lapsed", membership_type, -10),
            ("gone", membership_type, 10),
        ):
            Membership.objects.create(
                target_username=username, membership_type=held_type, expires_at=now + datetime.timedelta(days=days)
            )
        embargoed = [
            FreeIPAUser(name, {"uid": [name], **self._country_attr_data("RU")}) for name in ("twice", "lapsed")
        ]
        committee_group = FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"member_user": ["alice"]})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"]})
        contexts = record_template_contexts(self)

        with (
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=embargoed),
            patch_freeipa_users(alice),
        ):
            with override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=[]):
                call_command("membership_embargoed_members")
            self.assertEqual(contexts[settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME], [])

            with override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU"]):
                call_command("membership_embargoed_members")

        [ctx] = contexts[settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME]
        self.assertEqual([member["username"] for member in ctx["embargoed_members"]], ["twice"])

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU"])
    def test_command_skips_when_no_embargoed_members(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        membership_type = self._create_membership_type()

        Membership.objects.create(
            target_username="member1",
            membership_type=membership_type,
            expires_at=frozen_now + datetime.timedelta(days=10),
        )

        committee_group = FreeIPAGroup(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            {"member_user": ["alice"]},
        )

        member1 = FreeIPAUser(
            "member1",
            {
                "uid": ["member1"],
                "mail": ["member1@example.com"],
                "displayname": ["Member One"],
                **self._country_attr_data("US"),
            },
        )
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch("core.freeipa.user.FreeIPAUser.all", return_value=[member1, alice]):
                    with patch_freeipa_users(member1, alice):
                        call_command("membership_embargoed_members")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                context__template_name=settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME
            ).exists()
        )

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU"])
    def test_dry_run_does_not_queue_email(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        membership_type = self._create_membership_type()

        Membership.objects.create(
            target_username="member1",
            membership_type=membership_type,
            expires_at=frozen_now + datetime.timedelta(days=10),
        )

        committee_group = FreeIPAGroup(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            {"member_user": ["alice"]},
        )

        member1 = FreeIPAUser(
            "member1",
            {
                "uid": ["member1"],
                "mail": ["member1@example.com"],
                "displayname": ["Member One"],
                **self._country_attr_data("RU"),
            },
        )
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch("core.freeipa.user.FreeIPAUser.all", return_value=[member1, alice]):
                    with patch_freeipa_users(member1, alice):
                        call_command("membership_embargoed_members", "--dry-run")

        from post_office.models import Email

        self.assertFalse(
            Email.objects.filter(
                context__template_name=settings.MEMBERSHIP_COMMITTEE_EMBARGOED_MEMBERS_EMAIL_TEMPLATE_NAME
            ).exists()
        )

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU"])
    def test_command_dedupes_same_day_without_force(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        membership_type = self._create_membership_type()

        Membership.objects.create(
            target_username="member1",
            membership_type=membership_type,
            expires_at=frozen_now + datetime.timedelta(days=10),
        )

        committee_group = FreeIPAGroup(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            {"member_user": ["alice"]},
        )

        member1 = FreeIPAUser(
            "member1",
            {
                "uid": ["member1"],
                "mail": ["member1@example.com"],
                "displayname": ["Member One"],
                **self._country_attr_data("RU"),
            },
        )
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        from post_office.models import Email

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch("core.freeipa.user.FreeIPAUser.all", return_value=[member1, alice]):
                    with patch_freeipa_users(member1, alice):
                        call_command("membership_embargoed_members")
                        first_count = Email.objects.count()
                        call_command("membership_embargoed_members")
                        second_count = Email.objects.count()

        self.assertEqual(first_count, second_count)

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["RU"])
    def test_force_sends_even_if_already_sent_today(self) -> None:
        frozen_now = datetime.datetime(2026, 1, 1, 12, tzinfo=datetime.UTC)
        membership_type = self._create_membership_type()

        Membership.objects.create(
            target_username="member1",
            membership_type=membership_type,
            expires_at=frozen_now + datetime.timedelta(days=10),
        )

        committee_group = FreeIPAGroup(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            {"member_user": ["alice"]},
        )

        member1 = FreeIPAUser(
            "member1",
            {
                "uid": ["member1"],
                "mail": ["member1@example.com"],
                "displayname": ["Member One"],
                **self._country_attr_data("RU"),
            },
        )
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []},
        )

        from post_office.models import Email

        with patch("django.utils.timezone.now", return_value=frozen_now):
            with patch("core.freeipa.group.FreeIPAGroup.get", return_value=committee_group):
                with patch("core.freeipa.user.FreeIPAUser.all", return_value=[member1, alice]):
                    with patch_freeipa_users(member1, alice):
                        call_command("membership_embargoed_members")
                        first_count = Email.objects.count()
                        call_command("membership_embargoed_members", "--force")
                        second_count = Email.objects.count()

        self.assertEqual(first_count + 1, second_count)
