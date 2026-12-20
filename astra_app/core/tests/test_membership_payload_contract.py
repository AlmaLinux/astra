"""Lock the two membership-panel payloads to one shape.

The user profile and the organization detail page render the same membership
panel. They used to serialize it independently, and the organization side
shipped for months without a renewal CTA because the capability flag simply was
not in its payload -- nothing compared the two. These tests fail if the shapes
drift again.
"""

import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.membership import MembershipPanelEntry
from core.membership_payloads import (
    MEMBERSHIP_ENTRY_CAPABILITY_KEYS,
    serialize_membership_entry,
    serialize_pending_membership_entry,
)
from core.models import (
    Membership,
    MembershipRequest,
    MembershipType,
    Organization,
)
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import (
    camel_case_key_paths,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
)


class MembershipPayloadContractTests(TestCase):
    def setUp(self) -> None:
        self.enterContext(patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]))
        self.enterContext(patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]))
        ensure_core_categories()
        self._country_code_patcher = patch(
            "core.views_membership.user.block_action_without_country_code",
            return_value=None,
        )
        self._country_code_patcher.start()
        self.addCleanup(self._country_code_patcher.stop)

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "description": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        MembershipType.objects.update_or_create(
            code="platinum",
            defaults={
                "name": "Platinum Sponsor Member",
                "description": "Platinum Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-platinum",
            },
        )
        # Individual tiers for the user profile surface: an organization cannot
        # hold an individual membership and vice versa, so each surface needs a
        # two-tier category of its own to exercise the tier-change suggestion.
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "description": "Individual",
                "category_id": "individual",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-individual",
            },
        )
        MembershipType.objects.update_or_create(
            code="individual_plus",
            defaults={
                "name": "Individual Plus",
                "description": "Individual Plus",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
                "group_cn": "almalinux-individual-plus",
            },
        )
        # Keep the suggestion deterministic against migration-seeded tiers.
        MembershipType.objects.exclude(
            code__in=["gold", "platinum", "individual", "individual_plus"]
        ).update(enabled=False)

    def _organization_membership_entry(self, *, username: str) -> dict:
        memberships = self._organization_detail_payload(username=username)["organization"]["memberships"]
        self.assertTrue(memberships, "expected an active membership in the organization payload")
        return memberships[0]

    def _organization_detail_payload(self, *, username: str) -> dict:
        organization = Organization.objects.create(name="Acme", representative="bob")
        Membership.objects.create(
            target_organization=organization,
            membership_type_id="gold",
            expires_at=timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1),
        )

        actor = FreeIPAUser(username, {"uid": [username], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, username)
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=actor):
            response = self.client.get(
                reverse("api-organization-detail-page", args=[organization.pk]),
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _user_profile_membership_entry(self, *, username: str) -> dict:
        entries = self._user_profile_payload(username=username)["membership"]["entries"]
        self.assertTrue(entries, "expected an active membership in the user profile payload")
        return entries[0]

    def _user_profile_payload(self, *, username: str) -> dict:
        Membership.objects.create(
            target_username=username,
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1),
        )

        actor = FreeIPAUser(username, {"uid": [username], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, username)
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=actor):
            response = self.client.get(
                reverse("api-user-profile-detail", args=[username]),
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_both_surfaces_use_snake_case_keys(self) -> None:
        MembershipRequest.objects.create(
            requested_username="carol",
            membership_type_id="individual_plus",
            status=MembershipRequest.Status.pending,
        )

        self.assertEqual(camel_case_key_paths(self._organization_detail_payload(username="bob")), [])
        self.assertEqual(camel_case_key_paths(self._user_profile_payload(username="carol")), [])

    def test_membership_type_payload_carries_annual_dues(self) -> None:
        MembershipType.objects.filter(code="gold").update(annual_dues_usd=20000)

        payload = serialize_pending_membership_entry(
            MembershipRequest(pk=1, membership_type=MembershipType.objects.get(code="gold"), status="pending")
        )

        self.assertEqual(
            payload["membership_type"],
            {
                "name": "Gold Sponsor Member",
                "code": "gold",
                "description": "Gold Sponsor Member",
                "annual_dues_usd": 20000,
            },
        )

    def test_both_surfaces_identify_the_membership_for_committee_actions(self) -> None:
        organization_entry = self._organization_membership_entry(username="bob")
        profile_entry = self._user_profile_membership_entry(username="carol")

        self.assertEqual(organization_entry["id"], Membership.objects.get(target_organization__name="Acme").pk)
        self.assertEqual(profile_entry["id"], Membership.objects.get(target_username="carol").pk)

    def test_both_surfaces_emit_the_same_membership_entry_keys(self) -> None:
        organization_entry = self._organization_membership_entry(username="bob")
        profile_entry = self._user_profile_membership_entry(username="carol")

        self.assertEqual(
            set(organization_entry.keys()),
            set(profile_entry.keys()),
            "membership entry shapes drifted between the organization and user profile payloads",
        )

    def test_both_surfaces_emit_every_declared_capability_flag(self) -> None:
        organization_entry = self._organization_membership_entry(username="bob")
        profile_entry = self._user_profile_membership_entry(username="carol")

        for surface, entry in (("organization", organization_entry), ("user profile", profile_entry)):
            missing = MEMBERSHIP_ENTRY_CAPABILITY_KEYS - set(entry.keys())
            self.assertEqual(missing, set(), f"{surface} payload is missing capability flags: {sorted(missing)}")
            for key in MEMBERSHIP_ENTRY_CAPABILITY_KEYS:
                self.assertIsInstance(entry[key], bool, f"{surface} payload flag {key} must be a bool")

    def test_declared_capability_keys_match_the_serializer_output(self) -> None:
        """Guard the declaration itself: a new `can*` flag must join the frozenset."""

        entry = serialize_membership_entry(
            MembershipPanelEntry(
                membership=Membership(
                    pk=1,
                    membership_type=MembershipType.objects.get(code="gold"),
                    created_at=timezone.now(),
                    expires_at=timezone.now(),
                ),
                request_id=None,
                is_expiring_soon=True,
                has_pending_request_in_category=False,
                can_request_tier_change=True,
                tier_change_membership_type_code="platinum",
            ),
            can_act=True,
            can_view=True,
            can_manage=True,
            invoice=None,
            dues_usd=None,
        )
        boolean_capability_keys = {
            key for key, value in entry.items() if key.startswith("can") and isinstance(value, bool)
        }
        self.assertEqual(
            boolean_capability_keys,
            set(MEMBERSHIP_ENTRY_CAPABILITY_KEYS),
            "MEMBERSHIP_ENTRY_CAPABILITY_KEYS is out of sync with serialize_membership_entry",
        )

    def test_both_surfaces_emit_the_same_pending_entry_keys(self) -> None:
        shared = set(
            serialize_pending_membership_entry(
                MembershipRequest(pk=7, membership_type=MembershipType.objects.get(code="gold"), status="pending")
            ).keys()
        )

        organization = Organization.objects.create(name="Acme Pending", representative="bob")
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=organization,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )
        bob = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "bob")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=bob):
            response = self.client.get(
                reverse("api-organization-detail-page", args=[organization.pk]),
                HTTP_ACCEPT="application/json",
            )
        self.assertEqual(response.status_code, 200)
        pending = response.json()["organization"]["pending_memberships"]
        self.assertTrue(pending)
        self.assertEqual(set(pending[0].keys()), shared)

    def test_renewal_targets_the_held_tier_on_both_surfaces(self) -> None:
        """Renewal must re-request the held tier, never the tier-change suggestion."""

        organization_entry = self._organization_membership_entry(username="bob")
        profile_entry = self._user_profile_membership_entry(username="carol")

        for surface, entry in (("organization", organization_entry), ("user profile", profile_entry)):
            self.assertTrue(entry["can_renew"], f"{surface} entry should be renewable")
            self.assertEqual(
                entry["renewal_membership_type_code"],
                entry["membership_type"]["code"],
                f"{surface} renewal CTA must target the held tier",
            )

    def test_tier_change_suggests_a_different_tier_on_both_surfaces(self) -> None:
        """A "Change tier" CTA that pre-fills the held tier is a no-op for the user."""

        organization_entry = self._organization_membership_entry(username="bob")
        profile_entry = self._user_profile_membership_entry(username="carol")

        expected = (
            ("organization", organization_entry, "platinum"),
            ("user profile", profile_entry, "individual_plus"),
        )
        for surface, entry, suggested_code in expected:
            self.assertTrue(entry["can_request_tier_change"], f"{surface} entry should offer a tier change")
            self.assertEqual(
                entry["tier_change_membership_type_code"],
                suggested_code,
                f"{surface} tier-change CTA should suggest the neighbouring tier",
            )
            self.assertNotEqual(
                entry["tier_change_membership_type_code"],
                entry["membership_type"]["code"],
                f"{surface} tier-change CTA must not pre-fill the tier already held",
            )

    def test_capability_flags_are_withheld_from_a_read_only_reviewer(self) -> None:
        grant_permission("dave", ASTRA_VIEW_MEMBERSHIP)

        entry = self._organization_membership_entry(username="dave")

        self.assertTrue(entry["is_expiring_soon"])
        self.assertFalse(entry["can_renew"])
        self.assertEqual(entry["renewal_membership_type_code"], "")
        self.assertFalse(entry["can_request_tier_change"])
        self.assertEqual(entry["tier_change_membership_type_code"], "")

    def test_capability_flags_are_granted_to_a_committee_member(self) -> None:
        for permission in (ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP):
            grant_permission("erin", permission)

        entry = self._organization_membership_entry(username="erin")

        self.assertTrue(entry["can_renew"])
        self.assertEqual(entry["renewal_membership_type_code"], "gold")
