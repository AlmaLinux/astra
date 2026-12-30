import datetime
import json
from typing import override
from unittest.mock import patch

from django.http import HttpResponse
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import Email

from core.freeipa.user import FreeIPAUser
from core.membership_dues import effective_dues_usd
from core.membership_notes import add_note
from core.membership_request_workflow import put_membership_request_on_hold
from core.models import (
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    MembershipTypeCategory,
    Organization,
)
from core.tests.test_membership_dues import MembershipDuesTestMixin
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    ensure_membership_type,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)
from core.views_utils import BlockedAction


class MembershipRequestFormApiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        MembershipTypeCategory.objects.update_or_create(
            pk="individual",
            defaults={"name": "Individual", "is_individual": True, "is_organization": False, "sort_order": 0},
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="mirror",
            defaults={"name": "Mirror", "is_individual": True, "is_organization": True, "sort_order": 1},
        )
        MembershipTypeCategory.objects.update_or_create(
            pk="sponsorship",
            defaults={"name": "Sponsorship", "is_individual": False, "is_organization": True, "sort_order": 2},
        )

        ensure_membership_type("individual")
        ensure_membership_type("mirror", sort_order=1)
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "group_cn": "almalinux-silver",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
            },
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "group_cn": "almalinux-gold",
                "category_id": "sponsorship",
                "sort_order": 3,
                "enabled": True,
            },
        )

    def test_membership_request_page_bootstrap_uses_canonical_form_detail_endpoint(self) -> None:
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": [], "c": ["US"]},
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            page_response = self.client.get(reverse("membership-request"))
            api_response = self.client.get(reverse("api-membership-request-form-detail"))

        self.assertEqual(page_response.status_code, 200)
        self.assertContains(page_response, 'data-membership-request-form-root=""')
        self.assertContains(
            page_response,
            f'data-membership-request-form-api-url="{reverse("api-membership-request-form-detail")}"',
        )
        self.assertContains(
            page_response,
            f'data-membership-request-form-cancel-url="{reverse("user-profile", kwargs={"username": "alice"})}"',
        )
        self.assertContains(
            page_response, f'data-membership-request-form-submit-url="{reverse("api-membership-request-submit")}"'
        )
        self.assertContains(page_response, f'data-membership-request-form-privacy-policy-url="{reverse("privacy-policy")}"')
        self.assertNotContains(page_response, 'id="id_membership_type"')

        self.assertEqual(api_response.status_code, 200)
        payload = api_response.json()
        self.assertIsNone(payload["organization"])
        self.assertFalse(payload["no_types_available"])
        self.assertIsNone(payload["prefill_type_unavailable_name"])
        self.assertEqual(payload["form"]["fields"][0]["name"], "membership_type")
        self.assertEqual(payload["form"]["fields"][0]["widget"], "select")
        option_values = [entry["code"] for entry in payload["membership_types"]]
        self.assertEqual(option_values, ["individual", "mirror"])
        self.assertNotIn("cancel_url", payload)
        self.assertNotIn("submit_url", payload)
        self.assertNotIn("privacy_policy_url", payload)

    def test_organization_membership_request_bootstrap_uses_org_detail_endpoint(self) -> None:
        organization = Organization.objects.create(name="Acme Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type_id="silver")

        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": [], "c": ["US"]},
        )
        login_as_freeipa(self.client, "bob")

        with (
            patch_freeipa_users(bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            page_response = self.client.get(reverse("organization-membership-request", args=[organization.pk]))
            api_response = self.client.get(reverse("api-organization-membership-request-form-detail", args=[organization.pk]))

        self.assertEqual(page_response.status_code, 200)
        self.assertContains(page_response, 'data-membership-request-form-root=""')
        self.assertContains(
            page_response,
            f'data-membership-request-form-api-url="{reverse("api-organization-membership-request-form-detail", args=[organization.pk])}"',
        )
        self.assertContains(
            page_response,
            f'data-membership-request-form-cancel-url="{reverse("organization-detail", kwargs={"organization_id": organization.pk})}"',
        )
        self.assertContains(
            page_response,
            f'data-membership-request-form-submit-url="{reverse("api-organization-membership-request-submit", args=[organization.pk])}"',
        )
        self.assertNotContains(page_response, 'id="id_membership_type"')

        self.assertEqual(api_response.status_code, 200)
        payload = api_response.json()
        self.assertEqual(payload["organization"], {"id": organization.pk, "name": "Acme Org"})
        self.assertEqual(payload["form"]["fields"][0]["value"], "")
        option_values = [entry["code"] for entry in payload["membership_types"]]
        self.assertIn("mirror", option_values)
        self.assertNotIn("cancel_url", payload)
        self.assertNotIn("submit_url", payload)
        self.assertNotIn("rescind_url", payload)

    def test_organization_membership_request_form_detail_api_reports_no_types_when_all_org_types_are_unavailable(self) -> None:
        organization = Organization.objects.create(name="Acme Org", representative="bob")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type_id="silver")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type_id="mirror")
        MembershipRequest.objects.create(
            requested_username="",
            requested_organization=organization,
            membership_type_id="gold",
            status=MembershipRequest.Status.pending,
            responses=[{"Sponsorship details": "Pending tier change"}],
        )

        bob = FreeIPAUser(
            "bob",
            {"uid": ["bob"], "mail": ["bob@example.com"], "memberof_group": [], "c": ["US"]},
        )
        login_as_freeipa(self.client, "bob")

        with (
            patch_freeipa_users(bob),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            response = self.client.get(reverse("api-organization-membership-request-form-detail", args=[organization.pk]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["no_types_available"])
        self.assertEqual(payload["membership_types"], [])

    def test_membership_request_form_detail_api_rejects_non_get_with_json_and_private_no_cache(self) -> None:
        login_as_freeipa(self.client, "alice")

        with patch(
            "core.freeipa.user.FreeIPAUser.get",
            return_value=FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": [], "c": ["US"]}),
        ):
            response = self.client.post(reverse("api-membership-request-form-detail"))

        self.assertEqual(response.status_code, 405)
        self.assertJSONEqual(response.content, {"ok": False, "error": "Method not allowed."})
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_membership_request_form_detail_api_reports_why_create_access_is_blocked(self) -> None:
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": [], "c": ["US"]},
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(alice),
            patch(
                "core.views_membership.user.block_action_without_coc",
                return_value=BlockedAction(reason="Sign the CoC first.", fix_url="/settings/"),
            ),
        ):
            response = self.client.get(reverse("api-membership-request-form-detail"))

        self.assertEqual(response.status_code, 403)
        self.assertJSONEqual(response.content, {"ok": False, "error": "Sign the CoC first."})
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_form_detail_api_says_so_when_the_profile_cannot_be_read(self) -> None:
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})

        # The request is authenticated; the lookup the view makes afterwards finds nobody.
        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=[alice, None, None]):
            response = self.client.get(reverse("api-membership-request-form-detail"))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"], "Unable to load your FreeIPA profile.")

    def test_an_unknown_type_is_neither_prefilled_nor_accepted_and_dropped_questions_are_not_prefilled(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.rejected,
            responses=[{"A question nobody asks any more": "x"}, {"Contributions": "Packaging."}],
        )
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "alice")
        url = reverse("api-membership-request-form-detail")

        with (
            patch_freeipa_users(alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            unknown = self.client.get(url, {"membership_type": "nope"}).json()
            renewal = self.client.get(url, {"membership_type": "individual"}).json()
            submitted = self.client.post(reverse("api-membership-request-submit"), {"membership_type": "nope"})

        self.assertIsNone(unknown["prefill_type_unavailable_name"])
        values = {field["name"]: field.get("value") for field in renewal["form"]["fields"]}
        self.assertEqual(values["q_contributions"], "Packaging.")
        self.assertEqual(submitted.status_code, 400)
        self.assertIn("membership_type", submitted.json()["errors"])
        self.assertEqual(MembershipRequest.objects.count(), 1)

    def test_answers_to_another_types_questions_are_ignored_but_the_chosen_types_rules_are_not(self) -> None:
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": [], "c": ["US"]})
        login_as_freeipa(self.client, "alice")
        url = reverse("api-membership-request-submit")
        mirror_leftovers = {
            "q_domain": "not a domain",
            "q_pull_request": "x" * 3000,
            "q_sponsorship_details": "x" * 20000,
        }

        with (
            patch_freeipa_users(alice),
            patch("core.views_membership.user.block_action_without_coc", return_value=None),
            patch("core.views_membership.user.block_action_without_country_code", return_value=None),
        ):
            mirror = self.client.post(url, {"membership_type": "mirror", **mirror_leftovers})
            blank_individual = self.client.post(url, {"membership_type": "individual", **mirror_leftovers})
            individual = self.client.post(
                url, {"membership_type": "individual", "q_contributions": "Packaging.", **mirror_leftovers}
            )

        self.assertEqual(mirror.status_code, 400)
        self.assertEqual(set(mirror.json()["errors"]), {"q_domain", "q_pull_request"})
        self.assertEqual(blank_individual.status_code, 400)
        self.assertEqual(set(blank_individual.json()["errors"]), {"q_contributions"})
        self.assertEqual(individual.status_code, 200, individual.content)
        self.assertEqual(MembershipRequest.objects.get().responses, [{"Contributions": "Packaging."}])

    def test_organization_membership_request_form_detail_api_returns_json_not_found_for_non_representative(self) -> None:
        organization = Organization.objects.create(name="Acme Org", representative="bob")
        alice = FreeIPAUser(
            "alice",
            {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": [], "c": ["US"]},
        )
        login_as_freeipa(self.client, "alice")

        with patch_freeipa_users(alice):
            response = self.client.get(reverse("api-organization-membership-request-form-detail", args=[organization.pk]))

        self.assertEqual(response.status_code, 404)
        self.assertJSONEqual(response.content, {"ok": False, "error": "Not found."})
        self.assertEqual(response["Cache-Control"], "private, no-cache")

class MembershipRequestFormBlockedReasonApiTests(TestCase):
    """Why nothing can be requested: an open request is not the same as holding everything."""

    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_membership_type("individual")
        ensure_membership_type("mirror", sort_order=1)
        MembershipType.objects.exclude(code__in=["individual", "mirror"]).update(enabled=False)
        login_as_freeipa(self.client, "alice")
        self.enterContext(patch_freeipa_users(FreeIPAUser("alice", {"uid": ["alice"], "fasstatusnote": ["US"]})))
        self.enterContext(patch("core.views_membership.user.block_action_without_coc", return_value=None))

    def _request(self, code: str, status: str) -> MembershipRequest:
        return MembershipRequest.objects.create(requested_username="alice", membership_type_id=code, status=status)

    def _blocking(self) -> list[tuple[int, str, str]]:
        payload = self.client.get(reverse("api-membership-request-form-detail")).json()
        self.assertTrue(payload["no_types_available"])
        return [
            (entry["id"], entry["membership_type_name"], entry["status"]) for entry in payload["blocking_requests"]
        ]

    def test_names_every_open_request_that_is_in_the_way_the_one_to_answer_first(self) -> None:
        under_review = self._request("individual", MembershipRequest.Status.pending)
        on_hold = self._request("mirror", MembershipRequest.Status.on_hold)

        self.assertEqual(
            self._blocking(),
            [(on_hold.pk, "Mirror", "on_hold"), (under_review.pk, "Individual", "pending")],
        )

    def test_a_held_membership_and_an_open_request_blame_the_request_only(self) -> None:
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type_id="mirror")
        on_hold = self._request("individual", MembershipRequest.Status.on_hold)

        self.assertEqual(self._blocking(), [(on_hold.pk, "Individual", "on_hold")])

    def test_names_no_request_when_every_type_is_held(self) -> None:
        for code in ("individual", "mirror"):
            Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type_id=code)

        self.assertEqual(self._blocking(), [])


class MembershipRequestFormChoicesApiTests(TestCase):
    """What there is to choose from, and which type comes chosen."""

    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_membership_type("individual", description="")
        ensure_membership_type("mirror", sort_order=1, description="Stored words for mirrors.")
        for code in ("gold", "silver"):
            MembershipType.objects.update_or_create(
                code=code,
                defaults={"name": code.title(), "group_cn": f"almalinux-{code}", "category_id": "sponsorship"},
            )
        MembershipType.objects.exclude(code__in=["individual", "mirror", "gold", "silver"]).update(enabled=False)
        login_as_freeipa(self.client, "alice")
        self.enterContext(
            patch_freeipa_users(
                FreeIPAUser("alice", {"uid": ["alice"], "cn": ["Alice Example"], "fasstatusnote": ["US"]})
            )
        )
        self.enterContext(patch("core.views_membership.user.block_action_without_coc", return_value=None))

    def _payload(self, organization: Organization | None = None, **query: str) -> dict:
        url = (
            reverse("api-membership-request-form-detail")
            if organization is None
            else reverse("api-organization-membership-request-form-detail", args=[organization.pk])
        )
        return self.client.get(url, query).json()

    def test_several_types_leave_the_choice_to_the_applicant(self) -> None:
        payload = self._payload()

        self.assertEqual(payload["target_name"], "Alice Example")
        self.assertEqual([entry["code"] for entry in payload["membership_types"]], ["individual", "mirror"])
        self.assertEqual(payload["membership_types"][1]["description"], "Stored words for mirrors.")
        self.assertEqual(payload["membership_types"][1]["category"], "mirror")
        self.assertIsNone(payload["membership_types"][0]["held"])
        self.assertEqual(payload["form"]["fields"][0]["value"], "")

    def test_the_only_type_left_is_chosen(self) -> None:
        Membership.objects.create(expires_at=FAR_FUTURE, target_username="alice", membership_type_id="individual")

        self.assertEqual(self._payload()["form"]["fields"][0]["value"], "mirror")

    def test_an_organization_chooses_among_its_own_types_and_none_comes_chosen(self) -> None:
        organization = Organization.objects.create(name="Acme Org", representative="alice")
        Membership.objects.create(expires_at=FAR_FUTURE, target_organization=organization, membership_type_id="mirror")

        payload = self._payload(organization)

        self.assertEqual(payload["target_name"], "Acme Org")
        self.assertEqual({entry["code"] for entry in payload["membership_types"]}, {"gold", "silver"})
        self.assertEqual(payload["form"]["fields"][0]["value"], "")

    def test_a_new_request_offers_the_applicants_own_last_answers_only(self) -> None:
        for username, answer in (("alice", "My packages."), ("bob", "Bob's packages.")):
            MembershipRequest.objects.create(
                requested_username=username,
                membership_type_id="individual",
                status=MembershipRequest.Status.rescinded,
                responses=[{"Contributions": answer}],
            )

        values = {field["name"]: field["value"] for field in self._payload()["form"]["fields"]}

        self.assertEqual(values["q_contributions"], "My packages.")
        self.assertEqual(values["q_domain"], "")


class MembershipRequestFormRenewalApiTests(MembershipDuesTestMixin, TestCase):
    """The terms shown for after the approval are the ones the approval then writes."""

    @override
    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "rep1")
        for name in ("block_action_without_coc", "block_action_without_country_code"):
            self.enterContext(patch(f"core.views_membership.user.{name}", return_value=None))

    def _payload(self, code: str) -> dict:
        url = reverse("api-organization-membership-request-form-detail", args=[self.organization.pk])
        return self.client.get(url, {"membership_type": code}).json()

    def _type_entry(self, code: str) -> dict:
        [entry] = [entry for entry in self._payload(code)["membership_types"] if entry["code"] == code]
        return entry

    def test_a_tier_change_starts_a_term_at_the_approval_at_the_standard_price(self) -> None:
        current = self._active_gold(dues_usd=1000)

        entry = self._type_entry("ruby")

        self.assertEqual(
            entry["held"],
            {"code": "gold", "name": "Gold Sponsor Member", "expires_at": current.expires_at.isoformat(), "dues_usd": 1000},
        )
        # No date to give: the term starts on the day of the approval.
        self.assertEqual(entry["after"], {"expires_at": None, "dues_usd": 5000})

        approved_on = timezone.now().astimezone(datetime.UTC).date()
        granted = self._approve(self._request(self.ruby))
        self.assertEqual(granted.expires_at.date(), approved_on + datetime.timedelta(days=365))
        self.assertEqual(effective_dues_usd(granted), entry["after"]["dues_usd"])

    def test_a_renewal_extends_the_term_and_keeps_the_dues(self) -> None:
        for dues_usd, payable in ((1000, 1000), (None, 20000)):
            with self.subTest(dues_usd=dues_usd):
                Membership.objects.all().delete()
                MembershipRequest.objects.all().delete()
                current = self._active_gold(dues_usd=dues_usd, days=10)

                entry = self._type_entry("gold")

                self.assertEqual(entry["held"]["code"], "gold")
                self.assertEqual(
                    entry["after"],
                    {"expires_at": (current.expires_at + datetime.timedelta(days=365)).isoformat(), "dues_usd": payable},
                )
                granted = self._approve(self._request(self.gold))
                self.assertEqual(granted.expires_at.isoformat(), entry["after"]["expires_at"])
                self.assertEqual(effective_dues_usd(granted), payable)

    def test_the_last_answer_is_this_organizations_own(self) -> None:
        self._active_gold()
        other = Organization.objects.create(name="Other Org", representative="rep2")
        for organization, answer in ((self.organization, "Fund the build farm."), (other, "Other plans.")):
            MembershipRequest.objects.create(
                requested_organization=organization,
                membership_type=self.gold,
                status=MembershipRequest.Status.rejected,
                responses=[{"Sponsorship details": answer}],
            )

        # A tier change answers the same question as the tier held.
        values = {field["name"]: field["value"] for field in self._payload("ruby")["form"]["fields"]}

        self.assertEqual(values["q_sponsorship_details"], "Fund the build farm.")


class MembershipRequestSentPageTests(TestCase):
    """The page a sent request lands on says it arrived, and where the answer will come."""

    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_membership_type("individual")
        login_as_freeipa(self.client, "alice")
        self.enterContext(patch("core.views_membership.user.block_action_without_coc", return_value=None))

    def _send_and_open(self, attributes: dict[str, list[str]]) -> str:
        user = FreeIPAUser("alice", {"uid": ["alice"], "fasstatusnote": ["US"], **attributes})
        with patch_freeipa_users(user):
            response = self.client.post(
                reverse("api-membership-request-submit"),
                {"membership_type": "individual", "q_contributions": "Packaging."},
            )
            self.assertEqual(response.status_code, 200, response.content)
            url = reverse("membership-request-detail", args=[response.json()["id"]])
            page = self.client.get(url)
            self.assertNotContains(self.client.get(url), "We received your request.")
        return page.content.decode()

    def test_names_the_address_the_answer_goes_to_once(self) -> None:
        page = self._send_and_open({"mail": ["alice@example.org"]})

        self.assertInHTML(
            '<div class="alert alert-success"><strong>We received your request.</strong> '
            "The Membership Committee will read it and answer by email to alice@example.org.</div>",
            page,
        )
        self.assertLess(page.index("We received your request."), page.index("<h1"))
        self.assertEqual(page.count("We received your request."), 1)

    def test_names_no_address_when_there_is_none(self) -> None:
        page = self._send_and_open({})

        self.assertInHTML(
            '<div class="alert alert-success"><strong>We received your request.</strong> '
            "The Membership Committee will read it and answer by email.</div>",
            page,
        )


class MembershipRequestQuestionApiTests(TestCase):
    """The committee's question stands on the request's page, with the address it really went to."""

    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_membership_type("individual")
        ensure_membership_type("mirror", sort_order=1)
        login_as_freeipa(self.client, "alice")
        self.enterContext(
            patch_freeipa_users(
                *(make_freeipa_user(name, email=f"{name}@example.org") for name in ("alice", "bob", "carol"))
            )
        )
        self.membership_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            responses=[{"Contributions": "Packaging."}],
        )

    def _ask(self, question: str, *, send_rfi_email: bool = True) -> None:
        _log, email_error = put_membership_request_on_hold(
            membership_request=self.membership_request,
            actor_username="committee",
            rfi_message=question,
            send_rfi_email=send_rfi_email,
            application_url="https://accounts.example.org/membership/request/1/",
        )
        self.assertIsNone(email_error)

    def _detail(self) -> dict:
        url = reverse("api-membership-request-detail", args=[self.membership_request.pk])
        return self.client.get(url).json()

    def _question(self) -> dict | None:
        return self._detail()["self_service"]["question"]

    def _answer(self, **data: str) -> HttpResponse:
        url = reverse("api-membership-request-resubmit", args=[self.membership_request.pk])
        return self.client.post(url, {"q_contributions": "Packaging.", **data})

    def test_shows_the_open_question_and_where_it_was_sent(self) -> None:
        self.assertIsNone(self._question())
        self._ask("Which <EPEL> packages?")

        question = self._question()

        asked = self.membership_request.logs.get(action=MembershipLog.Action.on_hold)
        self.assertEqual(
            question,
            {"asked_at": asked.created_at.isoformat(), "email": "alice@example.org", "text": "Which <EPEL> packages?"},
        )

    def test_only_the_latest_question_is_open(self) -> None:
        self._ask("First question?")
        self.assertEqual(self._answer(answer="First answer.").status_code, 200)
        self.assertIsNone(self._question())
        self._ask("Second question?")

        self.assertEqual(self._question()["text"], "Second question?")
        self.assertNotIn("First question?", json.dumps(self._detail()))

    def test_a_custom_email_is_not_quoted_from_the_draft(self) -> None:
        self._ask("A draft the committee may rewrite.", send_rfi_email=False)
        self.assertEqual(self._question()["text"], "")
        self.assertEqual(self._question()["email"], "")

        email = Email.objects.create(
            from_email="c@example.org", to=["alice@example.org"], context={"send_mail_actor": "committee"}
        )
        add_note(
            membership_request=self.membership_request,
            username="committee",
            action={"type": "contacted", "kind": "rfi", "email_id": email.pk},
        )

        self.assertEqual(self._question()["text"], "")
        self.assertEqual(self._question()["email"], "alice@example.org")
        self.assertNotIn("A draft", json.dumps(self._detail()))

    def test_another_member_gets_nothing(self) -> None:
        self._ask("Which packages?")
        login_as_freeipa(self.client, "bob")

        response = self.client.get(reverse("api-membership-request-detail", args=[self.membership_request.pk]))

        self.assertEqual(response.status_code, 404)
        self.assertNotIn("Which packages?", response.content.decode())

    def test_a_new_representative_is_not_shown_the_previous_ones_address(self) -> None:
        organization = Organization.objects.create(name="Acme Org", representative="bob")
        self.membership_request = MembershipRequest.objects.create(
            requested_organization=organization,
            membership_type_id="mirror",
            responses=[{"Domain": "mirror.example.org"}],
        )
        self._ask("Is the mirror public?")
        organization.representative = "carol"
        organization.save(update_fields=["representative"])
        login_as_freeipa(self.client, "carol")

        question = self._question()

        self.assertEqual((question["text"], question["email"]), ("Is the mirror public?", ""))
        self.assertNotIn("bob@example.org", json.dumps(self._detail()))

    def test_the_answer_is_kept_with_the_request(self) -> None:
        self._ask("Which packages?")

        self.assertEqual(self._answer(answer="Three EPEL packages.").status_code, 200)

        self.membership_request.refresh_from_db()
        self.assertEqual(self.membership_request.status, MembershipRequest.Status.pending)
        self.assertEqual(
            self.membership_request.responses,
            [{"Contributions": "Packaging."}, {"Additional information": "Three EPEL packages."}],
        )

    def test_an_answer_that_would_overfill_the_additional_information_is_refused(self) -> None:
        self.membership_request.responses = [{"Contributions": "Packaging."}, {"Additional information": "x" * 4000}]
        self.membership_request.save(update_fields=["responses"])
        self._ask("Which packages?")

        response = self._answer(**{"q_additional_information": "x" * 4000, "answer": "y" * 1500})

        self.assertEqual(response.status_code, 400)
        self.assertIn("answer", response.json()["errors"])
