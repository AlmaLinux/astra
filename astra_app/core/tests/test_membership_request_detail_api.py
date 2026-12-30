from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import (
    FreeIPAPermissionGrant,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import (
    camel_case_key_paths,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)


class MembershipRequestDetailApiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()

        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={"is_individual": True, "is_organization": False, "sort_order": 0},
        )
        ensure_membership_type("mirror")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        for perm in (ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP, ASTRA_ADD_SEND_MAIL):
            grant_permission(committee_cn, perm, principal_type=FreeIPAPermissionGrant.PrincipalType.group)

    def test_committee_detail_page_is_vue_shell_and_api_returns_structured_payload(self) -> None:
        membership_type = MembershipType.objects.get(code="mirror")
        membership_request = MembershipRequest.objects.create(
            requested_username="bob",
            membership_type=membership_type,
            responses=[
                {"Domain": "mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )
        MembershipLog.objects.create(
            actor_username="alice",
            target_username="bob",
            target_organization=None,
            membership_type=membership_type,
            membership_request=membership_request,
            action=MembershipLog.Action.requested,
        )

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "givenname": ["Alice"],
                "sn": ["Requester"],
                "memberof_group": [],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "givenname": ["Bob"],
                "sn": ["Target"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, alice, bob):
            page_response = self.client.get(reverse("membership-request-detail", args=[membership_request.pk]))
            api_response = self.client.get(reverse("api-membership-request-detail", args=[membership_request.pk]))

        self.assertEqual(page_response.status_code, 200)
        self.assertContains(page_response, 'data-membership-request-detail-root=""')
        self.assertContains(
            page_response,
            f'data-membership-request-detail-api-url="{reverse("api-membership-request-detail", args=[membership_request.pk])}"',
        )
        self.assertContains(
            page_response,
            f'data-membership-request-detail-note-summary-url="{reverse("api-membership-request-notes-summary", args=[membership_request.pk])}"',
        )
        self.assertNotContains(page_response, "Request responses")

        self.assertEqual(api_response.status_code, 200)
        self.assertEqual(api_response.headers["Cache-Control"], "private, no-cache")
        payload = api_response.json()
        self.assertEqual(camel_case_key_paths(payload), [])
        self.assertEqual(payload["viewer"]["mode"], "committee")
        self.assertNotIn("title", payload["viewer"])
        self.assertNotIn("back_link", payload["viewer"])
        self.assertNotIn("status_display", payload["request"])
        self.assertTrue(payload["request"]["requested_by"]["show"])
        self.assertTrue(payload["request"]["requested_for"]["show"])
        self.assertNotIn("url", payload["request"]["requested_by"])
        self.assertNotIn("url", payload["request"]["requested_for"])
        self.assertNotIn("notes", payload)
        self.assertNotIn("contact_url", payload["committee"])
        self.assertEqual(payload["committee"]["reopen"], {"show": False})
        self.assertEqual(
            payload["committee"]["actions"],
            {
                "can_send_mail": True,
                "show_on_hold_approve": False,
                "can_set_dues": True,
            },
        )
        self.assertEqual(
            payload["request"]["responses"][0],
            {
                "question": "Domain",
                "answer_text": "mirror.example.org",
                "segments": [
                    {
                        "kind": "link",
                        "text": "mirror.example.org",
                        "url": "https://mirror.example.org",
                    }
                ],
            },
        )

    def test_detail_page_and_api_return_404_for_unauthorized_viewer(self) -> None:
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            responses=[{"Domain": "mirror.example.org"}],
        )

        outsider = FreeIPAUser(
            "mallory",
            {
                "uid": ["mallory"],
                "mail": ["mallory@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "mallory")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=outsider):
            page_response = self.client.get(reverse("membership-request-detail", args=[membership_request.pk]))
            api_response = self.client.get(reverse("api-membership-request-detail", args=[membership_request.pk]))

        self.assertEqual(page_response.status_code, 404)
        self.assertEqual(api_response.status_code, 404)
        self.assertEqual(api_response.headers["Content-Type"], "application/json")
        self.assertEqual(api_response.json(), {"ok": False, "error": "Not found."})

    def test_viewers_who_cannot_decide_requests_get_no_actions(self) -> None:
        grant_permission("viewer", ASTRA_VIEW_MEMBERSHIP)
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})
        login_as_freeipa(self.client, "viewer")

        for status in (MembershipRequest.Status.pending, MembershipRequest.Status.on_hold):
            with self.subTest(status=status), patch_freeipa_users(viewer):
                membership_request = MembershipRequest.objects.create(
                    requested_username=f"alice-{status}", membership_type_id="mirror", status=status
                )
                payload = self.client.get(
                    reverse("api-membership-request-detail", args=[membership_request.pk])
                ).json()
                approval = self.client.post(
                    reverse("api-membership-request-approve", args=[membership_request.pk])
                )

                self.assertEqual(payload["viewer"]["mode"], "committee")
                self.assertIsNone(payload["committee"]["actions"])
                self.assertEqual(approval.status_code, 403)

    def test_manage_only_committee_member_gets_committee_mode(self) -> None:
        # The committee queue is open to add-only members, so the detail pages it links to must be too.
        grant_permission(
            "membership-adders",
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            responses=[{"Domain": "mirror.example.org"}],
        )
        adder = FreeIPAUser("adder", {"uid": ["adder"], "memberof_group": ["membership-adders"]})

        login_as_freeipa(self.client, "adder")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=adder):
            page_response = self.client.get(reverse("membership-request-detail", args=[membership_request.pk]))
            api_response = self.client.get(reverse("api-membership-request-detail", args=[membership_request.pk]))

        self.assertEqual(page_response.status_code, 200)
        self.assertEqual(api_response.status_code, 200)
        self.assertEqual(api_response.json()["viewer"]["mode"], "committee")

    def test_self_service_detail_api_hides_committee_only_fields_and_skips_committee_payload_assembly(self) -> None:
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.approved,
            decided_by_username="reviewer",
            responses=[{"Domain": "mirror.example.org"}],
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "alice")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch(
                "core.views_membership.user.membership_request_detail_committee_payload",
                side_effect=AssertionError("committee payload should not be assembled for self-service viewers"),
            ),
        ):
            response = self.client.get(reverse("api-membership-request-detail", args=[membership_request.pk]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["viewer"]["mode"], "self_service")
        self.assertNotIn("committee", payload)
        self.assertNotIn("notes", payload)
        self.assertFalse(payload["request"]["requested_by"]["show"])
        self.assertFalse(payload["request"]["requested_for"]["show"])
        self.assertNotIn("decided_by_username", payload["request"])

    def test_self_service_org_request_keeps_organization_row_only_when_applicable(self) -> None:
        organization = Organization.objects.create(name="Example Org", representative="alice")
        membership_request = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=organization,
            membership_type_id="mirror",
            responses=[],
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "alice")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            response = self.client.get(reverse("api-membership-request-detail", args=[membership_request.pk]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["viewer"]["mode"], "self_service")
        self.assertFalse(payload["request"]["requested_by"]["show"])
        self.assertTrue(payload["request"]["requested_for"]["show"])
        self.assertEqual(payload["request"]["requested_for"]["name"], "Example Org")
        self.assertNotIn("label", payload["request"]["requested_for"])
        self.assertEqual(payload["request"]["requested_for"]["kind"], "organization")
        self.assertEqual(payload["request"]["requested_for"]["organization_id"], organization.pk)
        self.assertNotIn("url", payload["request"]["requested_for"])

    def test_committee_requester_detail_api_includes_self_service_rfi_controls(self) -> None:
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.on_hold,
            responses=[
                {"Domain": "mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
            ],
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "givenname": ["Alice"],
                "sn": ["Committee"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        login_as_freeipa(self.client, "alice")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            response = self.client.get(reverse("api-membership-request-detail", args=[membership_request.pk]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["viewer"]["mode"], "committee")
        self.assertIn("committee", payload)
        self.assertTrue(payload["self_service"]["can_resubmit"])
        self.assertIsNotNone(payload["self_service"]["form"])
        self.assertEqual(
            [field["name"] for field in payload["self_service"]["form"]["fields"]],
            ["q_domain", "q_pull_request", "q_additional_information", "answer"],
        )

    @override_settings(MEMBERSHIP_EMBARGOED_COUNTRY_CODES=["IR"])
    def test_committee_detail_of_an_organization_nobody_can_be_reached_at_has_no_contact_or_warning(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={"is_individual": False, "is_organization": True, "sort_order": 1},
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        login_as_freeipa(self.client, "reviewer")

        # "gone" is a representative whose account FreeIPA no longer has.
        for representative in ("", "gone"):
            with self.subTest(representative=representative):
                organization = Organization.objects.create(
                    name=f"Unreachable {representative}", representative=representative
                )
                membership_request = MembershipRequest.objects.create(
                    requested_organization=organization, membership_type_id="gold"
                )

                with patch_freeipa_users(reviewer):
                    response = self.client.get(
                        reverse("api-membership-request-detail", args=[membership_request.pk])
                    )

                self.assertEqual(response.status_code, 200)
                committee = response.json()["committee"]
                self.assertIsNone(committee["contact"])
                self.assertIsNone(committee["compliance_warning"])

    def test_committee_detail_api_includes_embargo_compliance_warning(self) -> None:
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            responses=[],
        )
        MembershipLog.objects.create(
            actor_username="reviewer",
            target_username="alice",
            target_organization=None,
            membership_type_id="mirror",
            membership_request=membership_request,
            action=MembershipLog.Action.requested,
        )

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "givenname": ["Alice"],
                "sn": ["User"],
                settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: ["IR"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, alice):
            response = self.client.get(reverse("api-membership-request-detail", args=[membership_request.pk]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            payload["committee"]["compliance_warning"],
            {"country_code": "IR", "country_label": "Iran (IR)"},
        )

    def test_web_addresses_inside_an_answer_are_links_and_the_rest_stays_text(self) -> None:
        answer = "Packages (see https://github.com/example/repo).\njavascript:alert(1) <b>http://example.org/a_(b)</b>"
        membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            responses=[{"Additional information": answer}],
        )
        login_as_freeipa(self.client, "alice")

        with patch_freeipa_users(make_freeipa_user("alice")):
            response = self.client.get(reverse("api-membership-request-detail", args=[membership_request.pk]))

        first = "https://github.com/example/repo"
        second = "http://example.org/a_(b)"
        self.assertEqual(
            response.json()["request"]["responses"][0]["segments"],
            [
                {"kind": "text", "text": "Packages (see "},
                {"kind": "link", "text": first, "url": first},
                {"kind": "text", "text": ").\njavascript:alert(1) <b>"},
                {"kind": "link", "text": second, "url": second},
                {"kind": "text", "text": "</b>"},
            ],
        )