
import datetime
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote_plus

from django.conf import settings
from django.http import HttpResponse
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipRequest, MembershipType, Organization
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_DELETE_MEMBERSHIP,
    ASTRA_VIEW_MEMBERSHIP,
    ASTRA_VIEW_USER_DIRECTORY,
)
from core.tests.utils_test_data import (
    capture_sent_emails,
    ensure_core_categories,
    ensure_email_templates,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)


class MembershipRequestsFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()

    def setUp(self) -> None:
        super().setUp()

        for perm in (ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP):
            grant_permission(
                settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
                perm,
                principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            )

    def test_user_can_request_membership_and_email_is_sent(self) -> None:
        from core.models import MembershipLog, MembershipRequest

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": None,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                # Membership requests are gated by having a valid country.
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                resp = self.client.post(
                    reverse("api-membership-request-submit"),
                    data={
                        "membership_type": "individual",
                        "q_contributions": "I contributed docs and CI improvements.",
                    },
                )

        self.assertEqual(resp.status_code, 200)
        req = MembershipRequest.objects.get(requested_username="alice", membership_type_id="individual")
        self.assertEqual(resp.json(), {"ok": True, "id": req.pk})
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertEqual(req.responses, [{"Contributions": "I contributed docs and CI improvements."}])
        self.assertTrue(MembershipLog.objects.filter(
            target_username="alice",
            membership_type_id="individual",
            action=MembershipLog.Action.requested,
        ).exists())

        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(kwargs["recipients"], ["alice@example.com"])
        self.assertEqual(kwargs["sender"], settings.DEFAULT_FROM_EMAIL)
        self.assertEqual(kwargs["template_name"], settings.MEMBERSHIP_REQUEST_SUBMITTED_EMAIL_TEMPLATE_NAME)
        self.assertEqual(kwargs["context"]["username"], "alice")
        self.assertIn("first_name", kwargs["context"])
        self.assertIn("last_name", kwargs["context"])
        self.assertIn("full_name", kwargs["context"])
        self.assertNotIn("displayname", kwargs["context"])
        self.assertEqual(kwargs["context"]["membership_type"], "Individual")

    def test_membership_request_submit_api_rejects_get(self) -> None:
        login_as_freeipa(self.client, "alice")

        resp = self.client.get(reverse("api-membership-request-submit"))

        self.assertEqual(resp.status_code, 405)
        self.assertFalse(resp.json()["ok"])

    def test_membership_request_submit_api_returns_field_errors(self) -> None:
        from core.models import MembershipRequest

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": None,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
        ):
            resp = self.client.post(reverse("api-membership-request-submit"), data={"membership_type": "individual"})

        self.assertEqual(resp.status_code, 400)
        payload = resp.json()
        self.assertFalse(payload["ok"])
        self.assertIn("q_contributions", payload["errors"])
        self.assertFalse(MembershipRequest.objects.exists())

    def test_user_membership_request_duplicate_category_message_matches_org_flow(self) -> None:
        from core.models import MembershipRequest

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": None,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        existing = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.post(
                reverse("api-membership-request-submit"),
                data={
                    "membership_type": "individual",
                    "q_contributions": "Another request should be blocked.",
                },
            )

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(
            resp.json(),
            {
                "ok": False,
                "error": "A membership request is already pending for that category.",
                "existing_request_id": existing.pk,
            },
        )
        self.assertEqual(MembershipRequest.objects.count(), 1)

    def _alice_submits_individual_request(self) -> HttpResponse:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
            patch("core.membership_request_workflow.queue_templated_email", side_effect=RuntimeError("SES is down")),
        ):
            return self.client.post(
                reverse("api-membership-request-submit"),
                data={"membership_type": "individual", "q_contributions": "Packaging."},
            )

    def test_submit_succeeds_with_a_warning_when_the_confirmation_email_fails(self) -> None:
        resp = self._alice_submits_individual_request()

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(MembershipRequest.objects.count(), 1)
        self.assertEqual(resp.json()["id"], MembershipRequest.objects.get().pk)
        self.assertTrue(resp.json()["warning"])

    @override_settings(MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_LIMIT=2, MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_WINDOW_SECONDS=600)
    def test_submit_rescind_loops_are_rate_limited_per_user(self) -> None:
        first = self._alice_submits_individual_request()
        self.assertEqual(first.status_code, 200)
        rescind = self.client.post(reverse("api-membership-request-rescind", args=[first.json()["id"]]))
        self.assertEqual(rescind.status_code, 200)

        second = self._alice_submits_individual_request()

        self.assertEqual(second.status_code, 429)
        self.assertEqual(MembershipRequest.objects.count(), 1)

    def test_a_concurrent_duplicate_that_passed_the_first_check_is_still_a_409(self) -> None:
        # Two submits both pass the unlocked pre-check; the one that gets the lock second sees the first's row.
        from core.views_membership import user as user_views

        existing_check = user_views._existing_open_request
        calls = iter([None])
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        existing = MembershipRequest.objects.create(
            requested_username="alice", membership_type_id="individual", status=MembershipRequest.Status.pending
        )
        with patch.object(
            user_views, "_existing_open_request", side_effect=lambda **kwargs: next(calls, None) or existing_check(**kwargs)
        ):
            resp = self._alice_submits_individual_request()

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["existing_request_id"], existing.pk)
        self.assertEqual(MembershipRequest.objects.count(), 1)

    def test_user_membership_request_duplicate_is_reported_even_when_the_answers_are_invalid(self) -> None:
        from core.models import MembershipRequest

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": None,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        existing = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.post(
                reverse("api-membership-request-submit"),
                data={"membership_type": "individual", "q_contributions": ""},
            )

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["existing_request_id"], existing.pk)

    def test_org_membership_request_duplicate_message_includes_request_link(self) -> None:
        from core.models import MembershipRequest, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "group_cn": "almalinux-gold",
                "acceptance_template": None,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="alice")
        existing = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.on_hold,
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.post(
                reverse("api-organization-membership-request-submit", kwargs={"organization_id": org.pk}),
                data={
                    "membership_type": "gold",
                    "q_sponsorship_details": "Duplicate organization request.",
                },
            )

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["existing_request_id"], existing.pk)
        self.assertEqual(MembershipRequest.objects.count(), 1)

    def test_membership_request_requires_signed_coc(self) -> None:
        from core.agreements import AgreementForUser
        from core.models import MembershipRequest

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": None,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        coc = AgreementForUser(
            cn=settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN,
            description="Code of Conduct",
            signed=False,
            applicable=True,
            enabled=True,
            groups=(),
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            with patch("core.views_utils.get_agreement_for_user", autospec=True, return_value=coc):
                page_resp = self.client.get(reverse("membership-request"))
                resp = self.client.post(
                    reverse("api-membership-request-submit"),
                    data={
                        "membership_type": "individual",
                        "q_contributions": "I contributed docs and CI improvements.",
                    },
                )

        # The form page sends the user to sign it first; the API refuses outright.
        self.assertEqual(page_resp.status_code, 302)
        expected = (
            f"{reverse('settings')}?tab=agreements&agreement={quote_plus(settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN)}"
        )
        location = str(page_resp["Location"])
        self.assertTrue(location.startswith(expected))
        self.assertIn("return=", location)
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.json()["ok"])
        self.assertEqual(MembershipRequest.objects.count(), 0)

    def test_membership_request_form_uses_eligibility_helper_as_pending_ssot(self) -> None:
        from core.models import MembershipRequest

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

        MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch(
                "core.forms_membership.get_membership_request_eligibility",
                return_value=SimpleNamespace(
                    blocked_membership_type_codes=set(),
                    pending_membership_category_ids=set(),
                ),
            ),
            patch("core.views_utils.has_signed_coc", return_value=True),
        ):
            resp = self.client.get(reverse("membership-request"))
            api_resp = self.client.get(reverse("api-membership-request-form-detail"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'data-membership-request-form-api-url="{reverse("api-membership-request-form-detail")}"',
        )
        payload = api_resp.json()
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertEqual(option_values, ["individual", "mirror"])

    def test_membership_request_form_api_exposes_mirror_question_placeholders(self) -> None:

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_utils.has_signed_coc", return_value=True),
        ):
            api_resp = self.client.get(reverse("api-membership-request-form-detail"))

        self.assertEqual(api_resp.status_code, 200)
        placeholders = {field["name"]: field["attrs"].get("placeholder") for field in api_resp.json()["form"]["fields"]}
        self.assertEqual(placeholders["q_domain"], "https://almalinux.mydomain.com")
        self.assertEqual(placeholders["q_pull_request"], "https://github.com/AlmaLinux/mirrors/pull/620")

    def test_membership_request_post_blocks_when_eligibility_marks_category_under_review(self) -> None:
        from core.models import MembershipRequest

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

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.post(
                reverse("api-membership-request-submit"),
                data={
                    "membership_type": "individual",
                    "q_contributions": "Please review.",
                },
            )

        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["error"], "A membership request is already pending for that category.")
        self.assertEqual(
            MembershipRequest.objects.filter(
                requested_username="alice",
                membership_type_id="individual",
            ).count(),
            1,
        )

    def test_membership_request_blocks_category_with_pending_request(self) -> None:
        from core.models import MembershipRequest, MembershipTypeCategory

        MembershipTypeCategory.objects.filter(pk="individual").update(is_individual=True, sort_order=1)
        MembershipTypeCategory.objects.filter(pk="mirror").update(is_individual=True, sort_order=2)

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
            code="individual_plus",
            defaults={
                "name": "Individual Plus",
                "group_cn": "almalinux-individual-plus",
                "category_id": "individual",
                "sort_order": 1,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 2,
                "enabled": True,
            },
        )

        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.get(f"{reverse('membership-request')}?membership_type=individual")
            api_resp = self.client.get(f"{reverse('api-membership-request-form-detail')}?membership_type=individual")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'data-membership-request-form-api-url="{reverse("api-membership-request-form-detail")}?membership_type=individual"',
        )
        payload = api_resp.json()
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertEqual(payload["prefill_type_unavailable_name"], "Individual")
        self.assertNotIn("individual", option_values)
        self.assertNotIn("individual_plus", option_values)
        self.assertEqual(option_values, ["mirror"])

    def test_membership_request_allows_other_type_in_category_when_active(self) -> None:
        from core.models import Membership, MembershipTypeCategory

        MembershipTypeCategory.objects.filter(pk="individual").update(is_individual=True, sort_order=1)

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
            code="individual_plus",
            defaults={
                "name": "Individual Plus",
                "group_cn": "almalinux-individual-plus",
                "category_id": "individual",
                "sort_order": 1,
                "enabled": True,
            },
        )

        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=200),
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.get(f"{reverse('membership-request')}?membership_type=individual")
            api_resp = self.client.get(f"{reverse('api-membership-request-form-detail')}?membership_type=individual")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'data-membership-request-form-api-url="{reverse("api-membership-request-form-detail")}?membership_type=individual"',
        )
        payload = api_resp.json()
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertNotIn("individual", option_values)
        self.assertIn("individual_plus", option_values)

    def test_membership_request_allows_renewal_when_expiring_soon(self) -> None:
        from core.models import Membership, MembershipTypeCategory

        MembershipTypeCategory.objects.filter(pk="individual").update(is_individual=True, sort_order=1)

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
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1),
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.get(reverse("membership-request"))
            api_resp = self.client.get(reverse("api-membership-request-form-detail"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'data-membership-request-form-api-url="{reverse("api-membership-request-form-detail")}"',
        )
        payload = api_resp.json()
        option_values = [
            option["value"]
            for group in payload["form"]["fields"][0]["option_groups"]
            for option in group["options"]
        ]
        self.assertIn("individual", option_values)

    def test_membership_request_renewal_prefills_last_request_answers(self) -> None:
        from core.models import Membership, MembershipRequest, MembershipTypeCategory

        MembershipTypeCategory.objects.filter(pk="individual").update(is_individual=True, sort_order=1)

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
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=settings.MEMBERSHIP_EXPIRING_SOON_DAYS - 1),
        )

        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.approved,
            responses=[{"Contributions": "Prior renewal context"}],
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "fasstatusnote": ["US"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            resp = self.client.get(f"{reverse('api-membership-request-form-detail')}?membership_type=individual")

        self.assertEqual(resp.status_code, 200)
        fields = {field["name"]: field for field in resp.json()["form"]["fields"]}
        self.assertEqual(fields["q_contributions"]["value"], "Prior renewal context")
        self.assertFalse(fields["q_contributions"]["disabled"])

    def test_renewal_prefill_prefers_canonical_additional_information_over_legacy_alias(self) -> None:
        from core.models import MembershipRequest
        from core.views_membership.user import _renewal_prefill_responses

        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={
                "name": "Mirror",
                "group_cn": "almalinux-mirror",
                "category_id": "mirror",
                "sort_order": 0,
                "enabled": True,
            },
        )

        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="mirror",
            status=MembershipRequest.Status.approved,
            responses=[
                {"Domain": "https://mirror.example.org"},
                {"Pull request": "https://github.com/AlmaLinux/mirrors/pull/123"},
                {"Additional information": "Canonical clarification"},
                {"Additional info": "Legacy clarification"},
            ],
        )

        initial = _renewal_prefill_responses(
            membership_type_code="mirror",
            username="alice",
            organization=None,
        )

        self.assertEqual(initial.get("q_domain"), "https://mirror.example.org")
        self.assertEqual(initial.get("q_pull_request"), "https://github.com/AlmaLinux/mirrors/pull/123")
        self.assertEqual(initial.get("q_additional_information"), "Canonical clarification")

    def test_committee_can_approve_request_adds_user_to_group_logs_and_emails(self) -> None:
        from core.models import MembershipLog, MembershipRequest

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
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        grant_permission(committee_cn, ASTRA_ADD_SEND_MAIL, principal_type=FreeIPAPermissionGrant.PrincipalType.group)
        grant_permission(
            committee_cn,
            ASTRA_VIEW_USER_DIRECTORY,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock:
                with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.approved)
        add_mock.assert_called_once()
        _, call_kwargs = add_mock.call_args
        self.assertEqual(call_kwargs["group_name"], "almalinux-individual")

        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            ).exists()
        )

        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(kwargs["recipients"], ["alice@example.com"])
        self.assertEqual(kwargs["template_name"], "membership-request-approved-individual")

    def test_rejecting_or_ignoring_a_request_decided_in_the_meantime_is_a_400(self) -> None:
        # A stale page: a colleague approved the request after this reviewer loaded the queue.
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        req = MembershipRequest.objects.create(
            requested_username="alice", membership_type_id="individual", status=MembershipRequest.Status.approved
        )
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []})
        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer):
            for route, data in (("api-membership-request-reject", {"reason": "No"}), ("api-membership-request-ignore", {})):
                with self.subTest(route=route):
                    resp = self.client.post(reverse(route, args=[req.pk]), data=data)
                    self.assertEqual(resp.status_code, 400)
                    self.assertIn("Only pending or on-hold requests", resp.json()["error"])

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.approved)

    def test_approval_warns_the_approver_when_the_freeipa_group_add_fails(self) -> None:
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "group_cn": "almalinux-individual", "category_id": "individual", "enabled": True},
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": []})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})
        login_as_freeipa(self.client, "reviewer")

        # The view runs outside a transaction in production, so its on-commit callbacks have
        # already run when it answers; TestCase would defer them past the response.
        with (
            patch_freeipa_users(reviewer, alice),
            patch("django.db.transaction.on_commit", side_effect=lambda callback, **kwargs: callback()),
            patch.object(FreeIPAUser, "add_to_group", autospec=True, side_effect=RuntimeError("FreeIPA is down")),
            patch("core.membership_request_workflow.queue_templated_email", autospec=True),
        ):
            resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        self.assertIn("FreeIPA", resp.json()["warning"])
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.approved)

    @override_settings(MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME="membership-renewal-approved")
    def test_committee_approve_user_renewal_sends_renewal_template(self) -> None:
        from core.models import Membership, MembershipRequest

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
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(
            kwargs["template_name"],
            settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME,
        )

    def test_approve_user_mirror_renewal_sends_the_individual_renewal_template(self) -> None:
        from core.membership_request_workflow import approve_membership_request
        from core.models import Membership, MembershipRequest

        # Mirror memberships can be held by users or organizations; a user's renewal
        # must not get the sponsor email, which needs an organization.
        Membership.objects.create(
            target_username="alice",
            membership_type_id="mirror",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="mirror")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
            patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            approve_membership_request(membership_request=req, actor_username="reviewer", send_approved_email=True)

        send_mock.assert_called_once()
        self.assertEqual(
            send_mock.call_args.kwargs["template_name"],
            settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME,
        )

    def test_committee_approve_is_blocked_if_configured_template_is_missing(self) -> None:
        import uuid

        from post_office.models import EmailTemplate

        from core.models import MembershipLog, MembershipRequest

        missing_name = f"missing-approval-template-{uuid.uuid4()}"
        EmailTemplate.objects.filter(name=missing_name).delete()
        self.assertFalse(EmailTemplate.objects.filter(name=missing_name).exists())

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": None,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        membership_type = MembershipType.objects.get(code="individual")
        self.assertIsNone(membership_type.acceptance_template_id)
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with override_settings(MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME=missing_name):
            self.assertEqual(settings.MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME, missing_name)
            with patch_freeipa_users(reviewer, alice):
                with patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock:
                    resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 400)
        error = resp.json()["error"]
        self.assertIn("Configured email template", error)
        self.assertIn(missing_name, error)
        self.assertIn("was not found", error)

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        add_mock.assert_not_called()
        self.assertFalse(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            ).exists()
        )

    def test_committee_approve_renewal_is_blocked_if_configured_renewal_template_is_missing(self) -> None:
        import uuid

        from post_office.models import EmailTemplate

        from core.models import Membership, MembershipLog, MembershipRequest

        missing_name = f"missing-renewal-template-{uuid.uuid4()}"
        EmailTemplate.objects.filter(name=missing_name).delete()
        self.assertFalse(EmailTemplate.objects.filter(name=missing_name).exists())

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": None,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        membership_type = MembershipType.objects.get(code="individual")
        self.assertIsNone(membership_type.acceptance_template_id)
        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with override_settings(MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME=missing_name):
            self.assertEqual(settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME, missing_name)
            with patch_freeipa_users(reviewer, alice):
                with patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock:
                    resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 400)
        error = resp.json()["error"]
        self.assertIn("Configured email template", error)
        self.assertIn(missing_name, error)
        self.assertIn("was not found", error)

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        add_mock.assert_not_called()
        self.assertFalse(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            ).exists()
        )

    @override_settings(MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME="membership-renewal-approved-contract")
    def test_resolve_approval_template_name_prefers_renewal_over_override_and_acceptance_template(self) -> None:
        from post_office.models import EmailTemplate

        from core.membership_request_workflow import _resolve_approval_template_name

        template, _created = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-individual",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Approved",
            },
        )
        membership_type, _created = MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": template,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

        resolved_template = _resolve_approval_template_name(
            membership_type=membership_type,
            is_organization_target=False,
            override="manual-override-template",
            previous_expires_at=timezone.now(),
        )

        self.assertEqual(
            resolved_template,
            settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME,
        )

    def test_committee_can_approve_request_with_custom_email_returns_send_mail_prefill(self) -> None:
        from core.models import MembershipLog, MembershipRequest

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
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with capture_sent_emails() as send_mock:
                    resp = self.client.post(
                        reverse("api-membership-request-approve", args=[req.pk]),
                        data={"custom_email": "1"},
                    )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.approved)
        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            ).exists()
        )

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "alice")
        self.assertEqual(send_mail["template"], settings.MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME)
        self.assertEqual(send_mail["context"]["group_cn"], "almalinux-individual")
        self.assertEqual(send_mail["cc"], [])
        self.assertEqual(send_mail["attachments"], [])

    def test_committee_approve_custom_email_send_mail_shows_only_action_notice(self) -> None:
        from core.models import MembershipRequest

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
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with capture_sent_emails() as send_mock:
                    resp = self.client.post(
                        reverse("api-membership-request-approve", args=[req.pk]),
                        data={"custom_email": "1"},
                    )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "alice")
        self.assertEqual(send_mail["template"], settings.MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME)
        self.assertEqual(send_mail["action_status"], "approved")

    @override_settings(MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME="membership-renewal-approved")
    def test_committee_approve_user_renewal_custom_email_preselects_renewal_template(self) -> None:
        from core.models import Membership, MembershipLog, MembershipRequest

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
            target_username="alice",
            membership_type_id="individual",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with capture_sent_emails() as send_mock:
                    resp = self.client.post(
                        reverse("api-membership-request-approve", args=[req.pk]),
                        data={"custom_email": "1"},
                    )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.approved)
        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            ).exists()
        )

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "alice")
        self.assertEqual(send_mail["template"], settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME)


    def test_committee_can_approve_org_request_sends_email_using_membership_type_template(self) -> None:
        from post_office.models import EmailTemplate

        from core.models import MembershipRequest, Organization

        template, _ = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-silver",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Org approval template",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "acceptance_template": template,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock:
                with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        add_mock.assert_called_once()
        _, add_kwargs = add_mock.call_args
        self.assertEqual(add_kwargs["group_name"], "almalinux-sponsor-silver")

        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(kwargs["recipients"], ["bob@example.com"])
        self.assertEqual(kwargs["template_name"], "membership-request-approved-silver")

    def test_committee_approve_org_renewal_sends_sponsorship_renewal_template(self) -> None:
        from post_office.models import EmailTemplate

        from core.models import Membership, MembershipRequest, Organization

        template, _ = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-silver",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Org approval template",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "acceptance_template": template,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(
            kwargs["template_name"],
            settings.ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME,
        )

    def test_committee_can_approve_org_request_with_custom_email_redirects_to_send_mail(self) -> None:
        from post_office.models import EmailTemplate

        from core.models import MembershipRequest, Organization

        template, _ = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-silver",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Org approval template",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "acceptance_template": template,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with capture_sent_emails() as send_mock:
                    resp = self.client.post(
                        reverse("api-membership-request-approve", args=[req.pk]),
                        data={"custom_email": "1"},
                    )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "bob")
        self.assertEqual(send_mail["template"], "membership-request-approved-silver")

    def test_committee_approve_org_renewal_custom_email_preselects_sponsorship_renewal_template(self) -> None:
        from post_office.models import EmailTemplate

        from core.models import Membership, MembershipRequest, Organization

        template, _ = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-silver",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Org approval template",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "acceptance_template": template,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with capture_sent_emails() as send_mock:
                    resp = self.client.post(
                        reverse("api-membership-request-approve", args=[req.pk]),
                        data={"custom_email": "1"},
                    )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "bob")
        self.assertEqual(send_mail["template"], settings.ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME)

    @override_settings(MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME="membership-renewal-approved")
    def test_committee_approve_org_renewal_custom_email_falls_back_when_rep_lookup_errors(self) -> None:
        import inspect

        from post_office.models import EmailTemplate

        from core.models import Membership, MembershipRequest, Organization

        template, _ = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-silver",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Org approval template",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "acceptance_template": template,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        def _get_user(username: str, respect_privacy: bool = True) -> FreeIPAUser | None:
            if username == "reviewer":
                return reviewer
            if username == "bob":
                in_custom_email_resolver = any(
                    frame.function == "_custom_email_recipient_for_request"
                    and frame.frame.f_globals.get("__name__") == "core.views_membership.committee"
                    for frame in inspect.stack()
                )
                if in_custom_email_resolver:
                    raise RuntimeError("transient FreeIPA failure")
                return bob
            return None

        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user):
            with patch("core.views_membership.committee.approve_membership_request", autospec=True):
                with capture_sent_emails() as send_mock:
                    resp = self.client.post(
                        reverse("api-membership-request-approve", args=[req.pk]),
                        data={"custom_email": "1"},
                    )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "manual")
        self.assertEqual(send_mail["to"], "cern@example.com")

    def test_custom_email_without_a_recipient_acts_and_warns_instead_of_opening_send_mail(self) -> None:
        from core.models import MembershipRequest, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )
        org = Organization.objects.create(name="Unreachable Org")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )
        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "mail": ["reviewer@example.com"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-membership-request-reject", args=[req.pk]),
                data={"reason": "Not eligible", "custom_email": "1"},
            )

        self.assertEqual(
            resp.json(),
            {
                "ok": True,
                "message": "Rejected request for Unreachable Org.",
                "warning": "No recipient is available for a custom email.",
            },
        )
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.rejected)

    def test_committee_approve_org_renewal_custom_email_prefers_private_representative(self) -> None:
        from post_office.models import EmailTemplate

        from core.models import Membership, MembershipRequest, Organization

        template, _ = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-silver",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Org approval template",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "acceptance_template": template,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        Membership.objects.create(
            target_organization=org,
            membership_type_id="silver",
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob_full = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "sn": ["Rep"],
                "cn": ["Bob Rep"],
                "displayname": ["Bob Rep"],
                "mail": ["bob@example.com"],
                "fasIsPrivate": ["TRUE"],
                "memberof_group": [],
            },
            respect_privacy=False,
        )

        def _get_user(username: str, *, respect_privacy: bool = True) -> FreeIPAUser | None:
            if username == "reviewer":
                return reviewer
            if username == "bob":
                return bob_full if not respect_privacy else FreeIPAUser(
                    "bob",
                    {
                        "uid": ["bob"],
                        "mail": ["bob@example.com"],
                        "fasIsPrivate": ["TRUE"],
                        "memberof_group": [],
                    },
                )
            return None

        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user):
            with patch("core.views_membership.committee.approve_membership_request", autospec=True):
                with capture_sent_emails() as send_mock:
                    resp = self.client.post(
                        reverse("api-membership-request-approve", args=[req.pk]),
                        data={"custom_email": "1"},
                    )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "bob")
        self.assertEqual(send_mail["template"], settings.ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME)


    def test_committee_can_approve_org_request_email_includes_org_contacts_and_representative_context(self) -> None:
        from core.models import MembershipRequest, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            representative="bob",
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                    resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        ctx = kwargs["context"]
        self.assertEqual(kwargs["recipients"], ["bob@example.com"])

        # Organization contact variables must always be present.
        self.assertEqual(ctx["business_contact_name"], "Biz")
        self.assertEqual(ctx["business_contact_email"], "biz@example.com")
        self.assertEqual(ctx["pr_marketing_contact_name"], "PR")
        self.assertEqual(ctx["pr_marketing_contact_email"], "pr@example.com")
        self.assertEqual(ctx["technical_contact_name"], "Tech")
        self.assertEqual(ctx["technical_contact_email"], "tech@example.com")

        # Representative context should be available via canonical user variables.
        self.assertEqual(ctx["username"], "bob")
        self.assertEqual(ctx["email"], "bob@example.com")
        self.assertEqual(ctx["first_name"], "Bob")
        self.assertEqual(ctx["last_name"], "User")
        self.assertEqual(ctx["full_name"], "Bob User")

    def test_uninterrupted_extension_preserves_membership_created_at(self) -> None:
        import datetime

        from core.models import Membership, MembershipLog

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
        membership_type = MembershipType.objects.get(code="individual")

        start_at = datetime.datetime(2025, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        extend_at = datetime.datetime(2025, 2, 1, 12, 0, 0, tzinfo=datetime.UTC)

        with patch("django.utils.timezone.now", autospec=True, return_value=start_at):
            first_log = MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=membership_type,
                previous_expires_at=None,
                membership_request=None,
            )

        membership = Membership.objects.get(target_username="alice", membership_type=membership_type)
        self.assertEqual(membership.created_at, start_at)

        # Simulate a missing current-state row (e.g. sync drift) while the membership
        # is still considered uninterrupted via logs.
        previous_expires_at = first_log.expires_at
        assert previous_expires_at is not None
        Membership.objects.filter(target_username="alice", membership_type=membership_type).delete()

        with patch("django.utils.timezone.now", autospec=True, return_value=extend_at):
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=membership_type,
                previous_expires_at=previous_expires_at,
                membership_request=None,
            )

        renewed = Membership.objects.get(target_username="alice", membership_type=membership_type)
        self.assertEqual(renewed.created_at, start_at)
        self.assertGreater(renewed.expires_at, previous_expires_at)

    def test_expired_membership_starts_new_term_and_resets_created_at(self) -> None:
        import datetime

        from core.models import Membership, MembershipLog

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
        membership_type = MembershipType.objects.get(code="individual")

        start_at = datetime.datetime(2024, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        after_expiry_at = datetime.datetime(2025, 7, 1, 12, 0, 0, tzinfo=datetime.UTC)

        with patch("django.utils.timezone.now", autospec=True, return_value=start_at):
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=membership_type,
                previous_expires_at=None,
                membership_request=None,
            )

        # Force an expired current-state row (simulating a lingering row from an old term).
        Membership.objects.filter(target_username="alice", membership_type=membership_type).update(
            expires_at=start_at,
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=after_expiry_at):
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=membership_type,
                previous_expires_at=start_at,
                membership_request=None,
            )

        current = Membership.objects.get(target_username="alice", membership_type=membership_type)
        self.assertEqual(current.created_at, after_expiry_at)

    def test_approving_a_renewal_that_held_a_lapsed_membership_keeps_created_at(self) -> None:
        import datetime

        from core.models import Membership, MembershipLog, MembershipRequest

        membership_type, _ = MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )
        start_at = datetime.datetime(2024, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        term_end = datetime.datetime(2025, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)
        approved_at = datetime.datetime(2025, 3, 1, 12, 0, 0, tzinfo=datetime.UTC)

        with patch("django.utils.timezone.now", autospec=True, return_value=start_at):
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=membership_type,
                membership_request=None,
            )
        Membership.objects.filter(target_username="alice").update(expires_at=term_end)
        # The committee took two months past the term end; the open request kept the member in force.
        renewal = MembershipRequest.objects.create(
            requested_username="alice", membership_type=membership_type, status=MembershipRequest.Status.pending
        )

        with patch("django.utils.timezone.now", autospec=True, return_value=approved_at):
            # The workflow closes the request before the approval is logged.
            renewal.status = MembershipRequest.Status.approved
            renewal.save(update_fields=["status"])
            MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=membership_type,
                previous_expires_at=None,
                membership_request=renewal,
            )

        current = Membership.objects.get(target_username="alice", membership_type=membership_type)
        self.assertEqual(current.created_at, start_at)
        self.assertGreater(current.expires_at, approved_at)

    def test_committee_can_reject_request_logs_and_emails_with_reason(self) -> None:
        from core.models import MembershipLog, MembershipRequest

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
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                resp = self.client.post(
                    reverse("api-membership-request-reject", args=[req.pk]),
                    data={"reason": "Missing required info"},
                )

        self.assertEqual(resp.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.rejected)

        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.rejected,
                rejection_reason__icontains="Missing required info",
            ).exists()
        )

        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(kwargs["recipients"], ["alice@example.com"])
        self.assertEqual(kwargs["template_name"], settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME)
        self.assertIn("first_name", kwargs["context"])
        self.assertIn("last_name", kwargs["context"])
        self.assertIn("full_name", kwargs["context"])
        self.assertNotIn("displayname", kwargs["context"])
        self.assertIn("Missing required info", kwargs["context"]["rejection_reason"])

    def test_committee_can_reject_org_request_with_custom_email_redirects_to_send_mail(self) -> None:
        from core.models import MembershipLog, MembershipRequest, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="CERN", business_contact_email="cern@example.com", representative="bob")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        reason = "Missing paperwork"

        with patch_freeipa_users(reviewer, bob):
            with capture_sent_emails() as send_mock:
                resp = self.client.post(
                    reverse("api-membership-request-reject", args=[req.pk]),
                    data={"reason": reason, "custom_email": "1"},
                )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.rejected)
        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_organization=org,
                membership_type_id="silver",
                action=MembershipLog.Action.rejected,
            ).exists()
        )

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "bob")
        self.assertEqual(send_mail["template"], settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME)
        self.assertEqual(send_mail["context"]["rejection_reason"], reason)
        self.assertEqual(send_mail["context"]["organization_name"], "CERN")

    def test_bulk_actions_send_org_reject_email(self) -> None:
        from core.models import MembershipRequest, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="CERN", business_contact_email="cern@example.com", representative="bob")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                resp = self.client.post(
                    reverse("api-membership-requests-bulk"),
                    data={"bulk_action": "reject", "selected": [str(req.pk)]},
                    content_type="application/json",
                )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(kwargs["recipients"], ["bob@example.com"])
        self.assertEqual(kwargs["template_name"], settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME)

    def test_bulk_actions_send_org_approve_email(self) -> None:
        from post_office.models import EmailTemplate

        from core.models import MembershipRequest, Organization

        template, _ = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-silver",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Org approval template",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "acceptance_template": template,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock:
                with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        resp = self.client.post(
                            reverse("api-membership-requests-bulk"),
                            data={"bulk_action": "approve", "selected": [str(req.pk)]},
                            content_type="application/json",
                        )

        self.assertEqual(resp.status_code, 200)
        add_mock.assert_called_once()
        _, add_kwargs = add_mock.call_args
        self.assertEqual(add_kwargs["group_name"], "almalinux-sponsor-silver")

        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        self.assertEqual(kwargs["recipients"], ["bob@example.com"])
        self.assertEqual(kwargs["template_name"], "membership-request-approved-silver")

    def test_committee_can_reject_request_with_custom_email_returns_send_mail_prefill(self) -> None:
        from core.models import MembershipLog, MembershipRequest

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
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        reason = "Missing required info"
        with patch_freeipa_users(reviewer, alice):
            with capture_sent_emails() as send_mock:
                resp = self.client.post(
                    reverse("api-membership-request-reject", args=[req.pk]),
                    data={"reason": reason, "custom_email": "1"},
                )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.rejected)
        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.rejected,
                rejection_reason__icontains=reason,
            ).exists()
        )

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "alice")
        self.assertEqual(send_mail["template"], settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME)
        self.assertEqual(send_mail["action_status"], "rejected")
        self.assertEqual(send_mail["context"]["rejection_reason"], reason)

    def test_committee_can_reject_org_request_email_includes_org_contacts_and_representative_context(self) -> None:
        from core.models import MembershipRequest, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_name="Biz",
            business_contact_email="biz@example.com",
            pr_marketing_contact_name="PR",
            pr_marketing_contact_email="pr@example.com",
            technical_contact_name="Tech",
            technical_contact_email="tech@example.com",
            representative="bob",
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch("core.membership_request_workflow.queue_templated_email", autospec=True) as send_mock:
                resp = self.client.post(
                    reverse("api-membership-request-reject", args=[req.pk]),
                    data={"reason": "Nope"},
                )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_called_once()
        _, kwargs = send_mock.call_args
        ctx = kwargs["context"]
        self.assertEqual(kwargs["recipients"], ["bob@example.com"])

        self.assertEqual(ctx["business_contact_name"], "Biz")
        self.assertEqual(ctx["business_contact_email"], "biz@example.com")
        self.assertEqual(ctx["pr_marketing_contact_name"], "PR")
        self.assertEqual(ctx["pr_marketing_contact_email"], "pr@example.com")
        self.assertEqual(ctx["technical_contact_name"], "Tech")
        self.assertEqual(ctx["technical_contact_email"], "tech@example.com")

        self.assertEqual(ctx["username"], "bob")
        self.assertEqual(ctx["email"], "bob@example.com")
        self.assertEqual(ctx["first_name"], "Bob")
        self.assertEqual(ctx["last_name"], "User")
        self.assertEqual(ctx["full_name"], "Bob User")

    def test_reject_requires_post(self) -> None:
        from core.models import MembershipRequest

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
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        login_as_freeipa(self.client, "reviewer")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("api-membership-request-reject", args=[req.pk]))

        self.assertEqual(resp.status_code, 405)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)

    def test_committee_can_approve_org_request_with_representative_redirects_to_send_mail_users(self) -> None:
        from post_office.models import EmailTemplate

        from core.models import MembershipRequest, Organization

        template, _ = EmailTemplate.objects.update_or_create(
            name="membership-request-approved-silver",
            defaults={
                "subject": "Approved",
                "content": "Approved",
                "html_content": "<p>Approved</p>",
                "description": "Org approval template",
            },
        )

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "almalinux-sponsor-silver",
                "acceptance_template": template,
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, bob):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with capture_sent_emails() as send_mock:
                    resp = self.client.post(
                        reverse("api-membership-request-approve", args=[req.pk]),
                        data={"custom_email": "1"},
                    )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "bob")
        self.assertEqual(send_mail["template"], "membership-request-approved-silver")

    def test_committee_can_reject_org_request_with_representative_redirects_to_send_mail_users(self) -> None:
        from core.models import MembershipLog, MembershipRequest, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor",
                "group_cn": "",
                "category_id": "sponsorship",
                "sort_order": 0,
                "enabled": True,
            },
        )

        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="bob",
        )
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="silver",
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        reason = "Missing paperwork"
        with patch_freeipa_users(reviewer, bob):
            with capture_sent_emails() as send_mock:
                resp = self.client.post(
                    reverse("api-membership-request-reject", args=[req.pk]),
                    data={"reason": reason, "custom_email": "1"},
                )

        self.assertEqual(resp.status_code, 200)
        send_mock.assert_not_called()

        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.rejected)
        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_organization=org,
                membership_type_id="silver",
                action=MembershipLog.Action.rejected,
            ).exists()
        )

        send_mail = resp.json()["send_mail"]
        self.assertEqual(send_mail["type"], "users")
        self.assertEqual(send_mail["to"], "bob")
        self.assertEqual(send_mail["template"], settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME)
        self.assertEqual(send_mail["context"]["rejection_reason"], reason)

    def test_committee_can_ignore_request_logs_and_does_not_email(self) -> None:
        from core.models import MembershipLog, MembershipRequest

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
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            with capture_sent_emails() as send_mock:
                resp = self.client.post(reverse("api-membership-request-ignore", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.ignored)
        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.ignored,
            ).exists()
        )
        send_mock.assert_not_called()

    def test_extension_starts_when_current_membership_ends(self) -> None:
        import datetime

        from django.utils import timezone

        from core.models import Membership, MembershipLog, MembershipRequest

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

        now = timezone.now()
        current_expires = now + datetime.timedelta(days=100)
        Membership.objects.create(
            target_username="alice",
            membership_type_id="individual",
            expires_at=current_expires,
        )

        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer, alice):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True):
                with capture_sent_emails():
                    resp = self.client.post(reverse("api-membership-request-approve", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        latest = (
            MembershipLog.objects.filter(
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            )
            .order_by("-created_at")
            .first()
        )
        self.assertIsNotNone(latest)
        assert latest is not None
        expected = current_expires + datetime.timedelta(days=settings.MEMBERSHIP_VALIDITY_DAYS)
        self.assertEqual(latest.expires_at, expected)

    def test_pending_request_count_renders_in_nav_for_committee(self) -> None:
        from core.models import MembershipRequest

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
        MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        MembershipRequest.objects.create(requested_username="bob", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        grant_permission("reviewer", ASTRA_VIEW_USER_DIRECTORY)

        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            with patch(
                "core.freeipa.user.FreeIPAUser.find_lightweight_by_usernames",
                autospec=True,
                return_value={user.username: user for user in [reviewer, alice, bob] if user.username},
            ):
                resp = self.client.get(reverse("users"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'navbar-badge">2<')
        self.assertContains(resp, 'href="/membership/requests/"')
        self.assertContains(resp, 'Pending requests')

    def test_approval_expiry_is_end_of_day_utc(self) -> None:
        import datetime

        from core.models import MembershipLog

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
        mt = MembershipType.objects.get(code="individual")

        approved_at = datetime.datetime(2026, 1, 20, 10, 15, 0, tzinfo=datetime.UTC)
        with patch("django.utils.timezone.now", autospec=True, return_value=approved_at):
            log = MembershipLog.create_for_approval(
                actor_username="reviewer",
                target_username="alice",
                membership_type=mt,
            )

        expected_expires_at = datetime.datetime(
            2027,
            1,
            20,
            23,
            59,
            59,
            tzinfo=datetime.UTC,
        )
        self.assertEqual(log.expires_at, expected_expires_at)

    def test_committee_can_bulk_approve_requests(self) -> None:
        from core.models import MembershipLog, MembershipRequest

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

        req1 = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        req2 = MembershipRequest.objects.create(requested_username="bob", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, alice, bob):
            with patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock:
                with capture_sent_emails() as send_mock:
                    with self.captureOnCommitCallbacks(execute=True):
                        resp = self.client.post(
                            reverse("api-membership-requests-bulk"),
                            data={
                                "bulk_action": "approve",
                                "selected": [str(req1.pk), str(req2.pk)],
                            },
                            content_type="application/json",
                        )

        self.assertEqual(resp.status_code, 200)
        req1.refresh_from_db()
        req2.refresh_from_db()
        self.assertEqual(req1.status, MembershipRequest.Status.approved)
        self.assertEqual(req2.status, MembershipRequest.Status.approved)
        self.assertEqual(add_mock.call_count, 2)
        send_mock.assert_called()
        self.assertEqual(send_mock.call_count, 2)

        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            ).exists()
        )
        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="bob",
                membership_type_id="individual",
                action=MembershipLog.Action.approved,
            ).exists()
        )

    def test_committee_can_bulk_ignore_requests(self) -> None:
        from core.models import MembershipLog, MembershipRequest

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

        req1 = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        req2 = MembershipRequest.objects.create(requested_username="bob", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            with capture_sent_emails() as send_mock:
                resp = self.client.post(
                    reverse("api-membership-requests-bulk"),
                    data={
                        "bulk_action": "ignore",
                        "selected": [str(req1.pk), str(req2.pk)],
                    },
                    content_type="application/json",
                )

        self.assertEqual(resp.status_code, 200)
        req1.refresh_from_db()
        req2.refresh_from_db()
        self.assertEqual(req1.status, MembershipRequest.Status.ignored)
        self.assertEqual(req2.status, MembershipRequest.Status.ignored)
        send_mock.assert_not_called()
        self.assertTrue(MembershipLog.objects.filter(target_username="alice", action=MembershipLog.Action.ignored).exists())
        self.assertTrue(MembershipLog.objects.filter(target_username="bob", action=MembershipLog.Action.ignored).exists())

    def test_committee_can_bulk_reject_requests(self) -> None:
        from core.models import MembershipLog, MembershipRequest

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

        req1 = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        req2 = MembershipRequest.objects.create(requested_username="bob", membership_type_id="individual")

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(reviewer, alice, bob):
            with capture_sent_emails() as send_mock:
                resp = self.client.post(
                    reverse("api-membership-requests-bulk"),
                    data={
                        "bulk_action": "reject",
                        "selected": [str(req1.pk), str(req2.pk)],
                    },
                    content_type="application/json",
                )

        self.assertEqual(resp.status_code, 200)
        req1.refresh_from_db()
        req2.refresh_from_db()
        self.assertEqual(req1.status, MembershipRequest.Status.rejected)
        self.assertEqual(req2.status, MembershipRequest.Status.rejected)
        self.assertEqual(send_mock.call_count, 2)
        self.assertTrue(MembershipLog.objects.filter(target_username="alice", action=MembershipLog.Action.rejected).exists())
        self.assertTrue(MembershipLog.objects.filter(target_username="bob", action=MembershipLog.Action.rejected).exists())

    def test_bulk_approve_is_idempotent_for_approved(self) -> None:
        from core.models import MembershipRequest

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

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.approved,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.views_membership.committee.approve_membership_request", autospec=True) as approve_mock,
        ):
            resp = self.client.post(
                reverse("api-membership-requests-bulk"),
                data={
                    "bulk_action": "approve",
                    "selected": [str(req.pk)],
                },
            )

        self.assertEqual(resp.status_code, 200)
        approve_mock.assert_not_called()
        self.assertEqual(resp.json()["message"], "Selected request(s) already approved.")

    def test_bulk_reject_is_idempotent_for_rejected(self) -> None:
        from core.models import MembershipRequest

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

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.rejected,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.views_membership.committee.reject_membership_request", autospec=True) as reject_mock,
        ):
            resp = self.client.post(
                reverse("api-membership-requests-bulk"),
                data={
                    "bulk_action": "reject",
                    "selected": [str(req.pk)],
                },
            )

        self.assertEqual(resp.status_code, 200)
        reject_mock.assert_not_called()
        self.assertEqual(resp.json()["message"], "Selected request(s) already rejected.")

    def test_bulk_ignore_is_idempotent_for_ignored(self) -> None:
        from core.models import MembershipRequest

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

        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.ignored,
        )

        committee_cn = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [committee_cn],
            },
        )

        login_as_freeipa(self.client, "reviewer")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.views_membership.committee.ignore_membership_request", autospec=True) as ignore_mock,
        ):
            resp = self.client.post(
                reverse("api-membership-requests-bulk"),
                data={
                    "bulk_action": "ignore",
                    "selected": [str(req.pk)],
                },
            )

        self.assertEqual(resp.status_code, 200)
        ignore_mock.assert_not_called()
        self.assertEqual(resp.json()["message"], "Selected request(s) already ignored.")


class OrgApprovalTransactionTests(TransactionTestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()

    def test_org_approval_runs_in_transaction(self) -> None:
        from core.membership_request_workflow import approve_membership_request
        from core.models import MembershipRequest, MembershipTypeCategory, Organization

        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={
                "is_individual": False,
                "is_organization": True,
                "sort_order": 1,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "group_cn": "almalinux-gold",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        org = Organization.objects.create(name="Acme", representative="rep1")
        req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
        )

        rep = FreeIPAUser("rep1", {"uid": ["rep1"], "memberof_group": []})

        with (
            patch(
                "core.membership_request_workflow.missing_required_agreements_for_user_in_group",
                return_value=[],
            ),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=rep),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            approve_membership_request(
                membership_request=req,
                actor_username="reviewer",
                send_approved_email=False,
                approved_email_template_name=None,
            )


class MembershipRequestReopenFlowTests(TestCase):
    """Tests for the FEAT-05 committee reopen action on ignored requests."""

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()

        MembershipType.objects.update_or_create(
            code="individual",
            defaults={
                "name": "Individual",
                "group_cn": "almalinux-individual",
                "acceptance_template": None,
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
            },
        )

    def setUp(self) -> None:
        super().setUp()
        for perm in (ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP):
            grant_permission(
                settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
                perm,
                principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            )

    def _make_ignored_request(
        self,
        username: str = "alice",
        on_hold_at: datetime.datetime | None = None,
    ) -> MembershipRequest:
        req = MembershipRequest.objects.create(
            requested_username=username,
            membership_type_id="individual",
            status=MembershipRequest.Status.ignored,
        )
        req.decided_at = timezone.now()
        req.decided_by_username = "old_reviewer"
        update_fields = ["decided_at", "decided_by_username"]
        if on_hold_at is not None:
            req.on_hold_at = on_hold_at
            update_fields.append("on_hold_at")
        req.save(update_fields=update_fields)
        return req

    def _committee_user(self, username: str = "reviewer") -> FreeIPAUser:
        return FreeIPAUser(
            username,
            {
                "uid": [username],
                "mail": [f"{username}@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

    def test_committee_can_reopen_ignored_request(self) -> None:
        from core.models import MembershipLog, MembershipRequest

        req = self._make_ignored_request()
        reviewer = self._committee_user()
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(reverse("api-membership-request-reopen", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertIsNone(req.decided_at)
        self.assertEqual(req.decided_by_username, "")
        self.assertIsNone(req.on_hold_at)
        self.assertTrue(
            MembershipLog.objects.filter(
                actor_username="reviewer",
                target_username="alice",
                membership_type_id="individual",
                action=MembershipLog.Action.reopened,
            ).exists()
        )

    def test_committee_reopen_creates_audit_note(self) -> None:
        from core.models import Note

        req = self._make_ignored_request()
        reviewer = self._committee_user()
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            self.client.post(reverse("api-membership-request-reopen", args=[req.pk]))

        self.assertTrue(
            Note.objects.filter(
                membership_request=req,
                username="reviewer",
                action={"type": "request_reopened"},
            ).exists()
        )

    def test_non_committee_user_cannot_reopen_request(self) -> None:
        from core.models import MembershipRequest

        req = self._make_ignored_request()
        anonymous_user = FreeIPAUser(
            "interloper",
            {
                "uid": ["interloper"],
                "mail": ["interloper@example.com"],
                "memberof_group": [],
            },
        )
        login_as_freeipa(self.client, "interloper")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=anonymous_user):
            resp = self.client.post(reverse("api-membership-request-reopen", args=[req.pk]))

        self.assertEqual(resp.status_code, 403)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.ignored)

    def test_cannot_reopen_when_conflicting_open_request_exists(self) -> None:
        ignored_req = self._make_ignored_request(username="alice")
        # Create a conflicting pending request for the same user + type
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        reviewer = self._committee_user()
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(reverse("api-membership-request-reopen", args=[ignored_req.pk]))

        self.assertEqual(resp.status_code, 400)
        ignored_req.refresh_from_db()
        self.assertEqual(ignored_req.status, MembershipRequest.Status.ignored)
        error = resp.json()["error"].lower()
        self.assertTrue("open" in error or "conflict" in error or "already" in error)

    def test_reopen_clears_non_null_on_hold_at(self) -> None:
        req = self._make_ignored_request(on_hold_at=timezone.now())
        reviewer = self._committee_user()
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(reverse("api-membership-request-reopen", args=[req.pk]))

        self.assertEqual(resp.status_code, 200)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertIsNone(req.on_hold_at)

    def test_cannot_reopen_org_request_when_conflicting_open_request_exists(self) -> None:
        org = Organization.objects.create(
            name="CERN",
            business_contact_email="cern@example.com",
            representative="org-rep",
        )
        ignored_req = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="individual",
            status=MembershipRequest.Status.ignored,
            decided_at=timezone.now(),
            decided_by_username="old_reviewer",
        )
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=org,
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        reviewer = self._committee_user()
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(reverse("api-membership-request-reopen", args=[ignored_req.pk]))

        self.assertEqual(resp.status_code, 400)
        ignored_req.refresh_from_db()
        self.assertEqual(ignored_req.status, MembershipRequest.Status.ignored)
        error = resp.json()["error"].lower()
        self.assertTrue("open" in error or "conflict" in error or "already" in error)

    def test_reopen_non_ignored_request_is_blocked(self) -> None:
        from core.models import MembershipRequest

        # A pending request should not be reopenable
        req = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        reviewer = self._committee_user()
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(reverse("api-membership-request-reopen", args=[req.pk]))

        self.assertEqual(resp.status_code, 400)
        req.refresh_from_db()
        self.assertEqual(req.status, MembershipRequest.Status.pending)
        self.assertTrue(resp.json()["error"])
