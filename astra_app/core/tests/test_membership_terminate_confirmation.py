import datetime
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipType
from core.permissions import ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.test_membership_dues import MembershipDuesTestMixin
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users


class TerminateConfirmationTests(MembershipDuesTestMixin, TestCase):
    """The typed-name confirmation is checked by the server, not only by the browser."""

    def setUp(self) -> None:
        super().setUp()
        for permission in (ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP):
            grant_permission("committee", permission)
        self.enterContext(
            patch_freeipa_users(
                *(
                    FreeIPAUser(username, {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []})
                    for username in ("committee", "rep1")
                )
            )
        )
        login_as_freeipa(self.client, "committee")

    def _individual_membership(self, username: str) -> Membership:
        individual, _ = MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        return Membership.objects.create(
            target_username=username, membership_type=individual, expires_at=timezone.now() + datetime.timedelta(days=30)
        )

    def test_sponsorship_termination_needs_the_organization_name(self) -> None:
        url = reverse("api-membership-terminate", args=[self._active_gold().pk])

        for confirm in ("", "Some Other Org"):
            with self.subTest(confirm=confirm):
                response = self.client.post(url, data={"confirm": confirm, "reason": "Asked to leave."})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {"ok": False, "error": "Type the organization name to confirm the termination."},
                )
                self.assertTrue(Membership.objects.filter(target_organization=self.organization).exists())

        response = self.client.post(url, data={"confirm": f"  {self.organization.name.upper()} ", "reason": "Asked."})
        self.assertEqual(response.json(), {"ok": True})
        self.assertFalse(Membership.objects.filter(target_organization=self.organization).exists())

    def test_user_membership_termination_needs_the_username(self) -> None:
        url = reverse("api-membership-terminate", args=[self._individual_membership("rep1").pk])

        response = self.client.post(url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Type the username to confirm the termination."})
        self.assertTrue(Membership.objects.filter(target_username="rep1").exists())

        response = self.client.post(url, data={"confirm": "REP1", "reason": "Asked to leave."})
        self.assertEqual(response.json(), {"ok": True})
        self.assertFalse(Membership.objects.filter(target_username="rep1").exists())

    def test_a_member_missing_from_freeipa_can_still_be_terminated(self) -> None:
        # With no FreeIPA account there is no group access left to revoke.
        membership = self._individual_membership("ghost")

        response = self.client.post(
            reverse("api-membership-terminate", args=[membership.pk]), data={"confirm": "ghost", "reason": "Gone."}
        )

        self.assertEqual(response.json(), {"ok": True})
        self.assertFalse(Membership.objects.filter(target_username="ghost").exists())

    def test_a_freeipa_failure_keeps_the_membership(self) -> None:
        membership = self._individual_membership("rep1")

        with patch("core.views_membership.admin.terminate_membership", return_value=False):
            response = self.client.post(
                reverse("api-membership-terminate", args=[membership.pk]), data={"confirm": "rep1", "reason": "Asked."}
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "Failed to remove the FreeIPA group access, so the membership was not terminated."},
        )
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())

    def test_termination_needs_the_delete_permission_and_a_post(self) -> None:
        membership = self._individual_membership("rep1")
        url = reverse("api-membership-terminate", args=[membership.pk])

        self.assertEqual(self.client.get(url).status_code, 405)

        login_as_freeipa(self.client, "rep1")
        response = self.client.post(url, data={"confirm": "rep1"})

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())

    def test_termination_also_needs_the_change_permission(self) -> None:
        # Mirrors the UI's can_manage rule (change and delete).
        membership = self._individual_membership("rep1")
        grant_permission("deleter", ASTRA_DELETE_MEMBERSHIP)
        with patch_freeipa_users(FreeIPAUser("deleter", {"uid": ["deleter"], "memberof_group": []})):
            login_as_freeipa(self.client, "deleter")
            response = self.client.post(
                reverse("api-membership-terminate", args=[membership.pk]), data={"confirm": "rep1"}
            )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())
