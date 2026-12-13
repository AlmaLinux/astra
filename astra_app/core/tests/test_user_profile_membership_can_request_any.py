
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipRequest, MembershipType, MembershipTypeCategory
from core.tests.utils_test_data import FAR_FUTURE, login_as_freeipa, patch_freeipa_users


class UserProfileMembershipCanRequestAnyTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={"is_individual": True, "is_organization": False, "sort_order": 0},
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={"is_organization": True, "sort_order": 1},
        )

    def test_user_profile_detail_membership_can_request_any_false_when_all_eligible_types_have_open_requests(self) -> None:
        # Ensure the test is deterministic: only two membership types are requestable.
        MembershipType.objects.update(enabled=False)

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
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 1,
                "enabled": True,
            },
        )

        MembershipRequest.objects.create(
            requested_username="alex",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="alex",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
        )

        alex = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.com"],
                "memberof_group": [],
                "givenname": ["Alex"],
                "sn": ["User"],
            },
        )

        login_as_freeipa(self.client, "alex")
        with (
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alex),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                    "membership_can_manage": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alex"}))

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["membership"]["can_request_any"])

    def test_user_profile_detail_does_not_recommend_request_after_rejection(self) -> None:
        # Ensure the test is deterministic: only one membership type is requestable.
        MembershipType.objects.update(enabled=False)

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

        # The user previously opened a request and it was rejected.
        MembershipRequest.objects.create(
            requested_username="alex",
            membership_type_id="individual",
            status=MembershipRequest.Status.rejected,
        )

        alex = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.com"],
                "memberof_group": [],
                "givenname": ["Alex"],
                "sn": ["User"],
                "c": ["US"],
            },
        )

        login_as_freeipa(self.client, "alex")
        with (
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alex),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                    "membership_can_manage": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alex"}))

        self.assertEqual(resp.status_code, 200)
        recommended = resp.json()["account_setup"]["recommended_actions"]
        self.assertFalse(
            any(a.get("id") == "membership-request-recommended-alert" for a in recommended),
            "Did not expect a membership request recommendation after a rejected request.",
        )

    def test_user_profile_detail_membership_can_request_any_uses_effective_category_when_denorm_drifts(self) -> None:
        MembershipType.objects.update(enabled=False)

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

        Membership.objects.create(
            target_username="alex",
            membership_type_id="individual",
            expires_at=FAR_FUTURE,
        )

        alex = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.com"],
                "memberof_group": [],
                "givenname": ["Alex"],
                "sn": ["User"],
                "c": ["US"],
            },
        )

        login_as_freeipa(self.client, "alex")
        with (
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alex),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                    "membership_can_manage": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alex"}))

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["membership"]["can_request_any"])

    def test_user_profile_detail_required_actions_preserve_ids_and_agreement_metadata(self) -> None:
        MembershipType.objects.update(enabled=False)

        alex = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.com"],
                "memberof_group": [],
                "givenname": ["Alex"],
                "sn": ["User"],
            },
        )

        agreement = type("Agreement", (), {"cn": "coc", "enabled": True, "signed": False})

        login_as_freeipa(self.client, "alex")
        with (
            patch("core.views_users.has_enabled_agreements", return_value=True),
            patch("core.views_users.list_agreements_for_user", return_value=[agreement]),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alex),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                    "membership_can_manage": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alex"}))

        self.assertEqual(resp.status_code, 200)
        required_actions = {action["id"]: action for action in resp.json()["account_setup"]["required_actions"]}

        coc_action = required_actions["coc-not-signed-alert"]
        self.assertEqual(coc_action["agreement_cn"], "AlmaLinux Community Code of Conduct")
        self.assertEqual(set(coc_action.keys()), {"id", "agreement_cn"})

        country_action = required_actions["country-code-missing-alert"]
        self.assertNotIn("agreement_cn", country_action)
        self.assertEqual(country_action, {"id": "country-code-missing-alert"})

    def test_user_profile_detail_committee_viewer_gets_country_code(self) -> None:
        alex_data = {
            "uid": ["alex"],
            "mail": ["alex@example.com"],
            "memberof_group": [],
            "givenname": ["Alex"],
            "sn": ["User"],
            "fasPronoun": ["they/them"],
        }
        alex_data[settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR] = ["US"]
        alex = FreeIPAUser(
            "alex",
            alex_data,
        )
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
                "givenname": ["Review"],
                "sn": ["Er"],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with (
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch_freeipa_users(alex, reviewer),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": True,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                    "membership_can_manage": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alex"}))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["summary"]["viewer_is_membership_committee"])
        self.assertEqual(payload["summary"]["country_code"], "US")

    def test_user_profile_detail_committee_viewer_gets_empty_country_code_when_missing(self) -> None:
        alex = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "mail": ["alex@example.com"],
                "memberof_group": [],
                "givenname": ["Alex"],
                "sn": ["User"],
            },
        )
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
                "givenname": ["Review"],
                "sn": ["Er"],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with (
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch_freeipa_users(alex, reviewer),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": True,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                    "membership_can_manage": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alex"}))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["summary"]["viewer_is_membership_committee"])
        self.assertEqual(payload["summary"]["country_code"], "")

    def test_user_profile_detail_non_committee_viewer_does_not_get_country_code(self) -> None:
        alex_data = {
            "uid": ["alex"],
            "mail": ["alex@example.com"],
            "memberof_group": [],
            "givenname": ["Alex"],
            "sn": ["User"],
            "fasPronoun": ["they/them"],
        }
        alex_data[settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR] = ["US"]
        alex = FreeIPAUser(
            "alex",
            alex_data,
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
                "givenname": ["Bob"],
                "sn": ["Viewer"],
            },
        )

        login_as_freeipa(self.client, "bob")
        with (
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch_freeipa_users(alex, bob),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                    "membership_can_manage": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "alex"}))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertFalse(payload["summary"]["viewer_is_membership_committee"])
        self.assertEqual(payload["summary"]["pronouns"], "they/them")
        self.assertEqual(payload["summary"]["country_code"], "")
