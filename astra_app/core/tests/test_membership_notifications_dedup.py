import datetime
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from post_office.models import Email

from core.freeipa.client import clear_current_viewer_username, set_current_viewer_username
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.membership_notifications import (
    admin_group_emails,
    already_sent_today,
    committee_recipient_emails_for_permission_graceful,
    membership_requests_url,
    oldest_pending_membership_request_wait_time,
    organization_notification_recipient,
)
from core.models import FreeIPAPermissionGrant, MembershipRequest, Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.utils_test_data import grant_permission


class AlreadySentTodayTests(TestCase):
    def test_returns_true_for_matching_template_recipient_context(self) -> None:
        Email.objects.create(
            from_email="noreply@example.com",
            to="user@example.com",
            subject="Subject",
            message="Body",
            context={"membership_type_code": "gold", "template_name": "dedup-template-true"},
        )

        self.assertTrue(
            already_sent_today(
                template_name="dedup-template-true",
                recipient_email="user@example.com",
                extra_filters={"context__membership_type_code": "gold"},
            )
        )

    def test_returns_false_for_mismatched_context(self) -> None:
        Email.objects.create(
            from_email="noreply@example.com",
            to="user@example.com",
            subject="Subject",
            message="Body",
            context={"membership_type_code": "gold", "template_name": "dedup-template-false"},
        )

        self.assertFalse(
            already_sent_today(
                template_name="dedup-template-false",
                recipient_email="user@example.com",
                extra_filters={"context__membership_type_code": "silver"},
            )
        )

    @override_settings(PUBLIC_BASE_URL="")
    def test_membership_requests_url_returns_relative_path_when_public_base_missing(self) -> None:
        self.assertEqual(membership_requests_url(), "/membership/requests/")

    @override_settings(PUBLIC_BASE_URL="https://accounts.example.org/")
    def test_membership_requests_url_uses_public_base_when_present(self) -> None:
        self.assertEqual(membership_requests_url(), "https://accounts.example.org/membership/requests/")

    def test_oldest_pending_membership_request_wait_time_reports_days_from_twelve_on(self) -> None:
        frozen_now = timezone.make_aware(datetime.datetime(2026, 1, 21, 12, 0, 0))
        oldest_first = [
            MembershipRequest(requested_at=frozen_now - datetime.timedelta(days=12)),
            MembershipRequest(requested_at=frozen_now - datetime.timedelta(days=1)),
        ]
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self.assertEqual(oldest_pending_membership_request_wait_time(oldest_first), 12)

    def test_oldest_pending_membership_request_wait_time_skips_recent_requests(self) -> None:
        frozen_now = timezone.make_aware(datetime.datetime(2026, 1, 21, 12, 0, 0))
        recent = [MembershipRequest(requested_at=frozen_now - datetime.timedelta(days=12) + datetime.timedelta(hours=1))]
        with patch("django.utils.timezone.now", return_value=frozen_now):
            self.assertIsNone(oldest_pending_membership_request_wait_time(recent))
            self.assertIsNone(oldest_pending_membership_request_wait_time([]))


class OrganizationSponsorRecipientTests(TestCase):
    def test_representative_lookup_uses_delivery_safe_privacy_override(self) -> None:
        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
            business_contact_email="fallback@example.com",
        )

        def _get(username: str, **kwargs: object) -> object:
            self.assertEqual(username, "org-rep")
            self.assertFalse(kwargs.get("respect_privacy", True))
            return type("_Rep", (), {"email": "rep@example.com"})()

        with patch("core.membership_notifications.FreeIPAUser.get", side_effect=_get):
            recipient, _representative = organization_notification_recipient(organization)

        self.assertEqual("rep@example.com", recipient)

    def test_returns_representative_email_when_available(self) -> None:
        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
            business_contact_email="fallback@example.com",
        )

        rep = type("_Rep", (), {"email": "rep@example.com"})()
        with patch("core.membership_notifications.FreeIPAUser.get", return_value=rep):
            recipient, representative = organization_notification_recipient(organization)

        self.assertEqual("rep@example.com", recipient)
        self.assertIs(representative, rep)

    def test_falls_back_to_primary_contact_when_representative_missing_email(self) -> None:
        organization = Organization.objects.create(
            name="Example Org",
            representative="org-rep",
            business_contact_email="fallback@example.com",
        )

        rep = type("_Rep", (), {"email": ""})()
        with patch("core.membership_notifications.FreeIPAUser.get", return_value=rep):
            recipient, representative = organization_notification_recipient(organization)

        self.assertEqual("fallback@example.com", recipient)
        # Still returned: the contact is emailed in the representative's timezone.
        self.assertIs(representative, rep)

    def test_logs_a_warning_only_when_no_recipient_after_fallback(self) -> None:
        organization = Organization.objects.create(
            name="No Contact Org",
            representative="org-rep",
            business_contact_email="",
            pr_marketing_contact_email="",
            technical_contact_email="",
        )

        rep = type("_Rep", (), {"email": ""})()
        with (
            patch("core.membership_notifications.FreeIPAUser.get", return_value=rep),
            self.assertLogs("core.membership_notifications", level="WARNING") as logs,
        ):
            recipient, _representative = organization_notification_recipient(organization)

        self.assertEqual("", recipient)
        self.assertIn(f"organization id={organization.pk}", "\n".join(logs.output))


class CommitteeRecipientTests(TestCase):
    def test_committee_recipient_lookup_uses_delivery_safe_privacy_override(self) -> None:
        grant_permission("committee-user", ASTRA_ADD_MEMBERSHIP)

        def _get(username: str, **kwargs: object) -> object:
            self.assertFalse(kwargs.get("respect_privacy", True))
            if username == "committee-user":
                return type("_User", (), {"email": "committee@example.com", "is_active": True})()
            return type("_User", (), {"email": "", "is_active": True})()

        with patch("core.membership_notifications.FreeIPAUser.get", side_effect=_get):
            recipients, warnings = committee_recipient_emails_for_permission_graceful(
                permission=ASTRA_ADD_MEMBERSHIP,
            )

        self.assertEqual(["committee@example.com"], recipients)
        self.assertEqual([], warnings)

    def _recipients_with_groups(self, groups: dict[str, FreeIPAGroup], users: dict[str, FreeIPAUser]) -> list[str]:
        def _get_user(username: str, **kwargs: object) -> FreeIPAUser:
            return users[username]

        with (
            patch("core.freeipa.group.FreeIPAGroup.get", side_effect=groups.get),
            patch("core.membership_notifications.FreeIPAUser.get", side_effect=_get_user),
        ):
            recipients, _warnings = committee_recipient_emails_for_permission_graceful(
                permission=ASTRA_ADD_MEMBERSHIP,
            )
        return recipients

    def test_members_of_nested_groups_are_recipients_and_disabled_users_are_not(self) -> None:
        grant_permission("parent", ASTRA_ADD_MEMBERSHIP, principal_type=FreeIPAPermissionGrant.PrincipalType.group)
        groups = {
            "parent": FreeIPAGroup("parent", {"member_user": ["direct"], "member_group": ["child"]}),
            "child": FreeIPAGroup("child", {"member_user": ["nested", "disabled"]}),
        }
        users = {
            name: FreeIPAUser(
                name,
                {"uid": [name], "mail": [f"{name}@example.com"], "nsaccountlock": ["TRUE" if name == "disabled" else "FALSE"]},
            )
            for name in ("direct", "nested", "disabled")
        }

        self.assertCountEqual(
            ["direct@example.com", "nested@example.com"],
            self._recipients_with_groups(groups, users),
        )

    def test_groups_granted_through_settings_are_recipients(self) -> None:
        groups = {"settings-group": FreeIPAGroup("settings-group", {"member_user": ["viaconf"]})}
        users = {"viaconf": FreeIPAUser("viaconf", {"uid": ["viaconf"], "mail": ["viaconf@example.com"]})}

        with override_settings(FREEIPA_GROUP_PERMISSIONS={"settings-group": {ASTRA_ADD_MEMBERSHIP}}):
            self.assertEqual(["viaconf@example.com"], self._recipients_with_groups(groups, users))


class AdminGroupEmailsTests(TestCase):
    def test_private_admins_are_reached_while_a_viewer_is_set(self) -> None:
        admin_group = FreeIPAGroup("admins", {"member_user": ["private-admin"]})
        admin_data = {"uid": ["private-admin"], "mail": ["private-admin@example.com"], "fasIsPrivate": ["TRUE"]}

        def _get(username: str, *, respect_privacy: bool = True) -> FreeIPAUser:
            # Build a real user so a privacy-respecting lookup anonymizes it for the viewer.
            return FreeIPAUser(username, admin_data, respect_privacy=respect_privacy)

        set_current_viewer_username("someone-else")
        self.addCleanup(clear_current_viewer_username)
        with (
            patch("core.membership_notifications.FreeIPAGroup.get", return_value=admin_group),
            patch("core.membership_notifications.FreeIPAUser.get", side_effect=_get),
        ):
            self.assertEqual(admin_group_emails(), ["private-admin@example.com"])
