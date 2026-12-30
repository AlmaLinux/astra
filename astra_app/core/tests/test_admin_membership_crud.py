import datetime
import re
from unittest.mock import patch

from django.contrib import admin
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import ensure_core_categories, login_as_freeipa


class AdminMembershipCRUDTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

    def _freeipa_user_get(self, username: str, *args, **kwargs) -> FreeIPAUser | None:
        normalized_username = str(username or "").strip()
        if normalized_username == "alice":
            return FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        if normalized_username == "bob":
            return FreeIPAUser(
                "bob",
                {
                    "uid": ["bob"],
                    "mail": ["bob@example.org"],
                    "cn": ["Bob Example"],
                    "memberof_group": [],
                },
            )
        if normalized_username == "carol":
            return FreeIPAUser(
                "carol",
                {
                    "uid": ["carol"],
                    "mail": ["carol@example.org"],
                    "cn": ["Carol Example"],
                    "memberof_group": [],
                },
            )
        return None

    def _create_membership_type(
        self,
        *,
        code: str,
        name: str,
        group_cn: str,
        category_id: str,
        sort_order: int,
    ):
        from core.models import MembershipType

        membership_type, _created = MembershipType.objects.update_or_create(
            code=code,
            defaults={
                "name": name,
                "group_cn": group_cn,
                "category_id": category_id,
                "sort_order": sort_order,
                "enabled": True,
            },
        )
        return membership_type

    def _create_organization(self, *, name: str = "Example Org", representative: str = "carol"):
        from core.models import Organization

        return Organization.objects.create(
            name=name,
            representative=representative,
            country_code="US",
            business_contact_name="Business Contact",
            business_contact_email="biz@example.org",
            pr_marketing_contact_name="PR Contact",
            pr_marketing_contact_email="pr@example.org",
            technical_contact_name="Tech Contact",
            technical_contact_email="tech@example.org",
            website="https://example.org/",
            website_logo="https://example.org/logo.svg",
        )

    def test_membership_admin_changelist_is_reachable_for_authorized_admin(self) -> None:
        membership_type = self._create_membership_type(
            code="gold-sponsor",
            name="Gold Sponsor",
            group_cn="alma-gold-sponsor",
            category_id="sponsorship",
            sort_order=5,
        )
        organization = self._create_organization(name="Reachable Org")

        from core.models import MembershipLog

        MembershipLog.create_for_approval(
            actor_username="reviewer",
            membership_type=membership_type,
            approved_at=datetime.datetime(2026, 1, 2, 0, 0, tzinfo=datetime.UTC),
            target_organization=organization,
        )
        individual_type = self._create_membership_type(
            code="individual-basic", name="Individual Basic", group_cn="", category_id="individual", sort_order=10
        )
        MembershipLog.create_for_approval(
            actor_username="reviewer", membership_type=individual_type, target_username="bob"
        )

        login_as_freeipa(self.client, "alice")

        with patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
            response = self.client.get(reverse("admin:core_membership_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Reachable Org")
        self.assertContains(response, "Gold Sponsor")
        self.assertContains(response, ">bob</a></th>")

    def test_a_new_membership_has_no_expiry_until_the_admin_chooses_one(self) -> None:
        # Today as the default ended the membership the same evening.
        login_as_freeipa(self.client, "alice")
        now = datetime.datetime(2026, 12, 30, 15, 0, tzinfo=datetime.UTC)

        with (
            patch("django.utils.timezone.now", return_value=now),
            patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
        ):
            response = self.client.get(reverse("admin:core_membership_add"))

        expires_on = response.context["adminform"].form["expires_on"]
        self.assertIsNone(expires_on.value())
        self.assertTrue(expires_on.field.required)
        self.assertContains(response, "A normal term ends on Dec 30, 2027.")

    def test_the_add_form_refuses_a_membership_that_does_not_fit_its_target(self) -> None:
        from core.models import Membership

        sponsorship = self._create_membership_type(
            code="gold-sponsor", name="Gold Sponsor", group_cn="alma-gold", category_id="sponsorship", sort_order=5
        )
        individual = self._create_membership_type(
            code="individual-basic", name="Basic", group_cn="alma-basic", category_id="individual", sort_order=10
        )
        organization = str(self._create_organization().pk)
        fits_user = {"target_kind": "user", "target_username": "bob", "membership_type": individual.pk}
        fits_organization = {
            "target_kind": "organization",
            "target_organization": organization,
            "membership_type": sponsorship.pk,
        }
        cases = (
            (fits_user | {"target_username": ""}, "target_username", "Select a user membership target."),
            (
                fits_user | {"target_organization": organization},
                "target_organization",
                "User memberships cannot also target an organization.",
            ),
            (
                fits_organization | {"target_organization": ""},
                "target_organization",
                "Select an organization membership target.",
            ),
            (
                fits_organization | {"target_username": "bob"},
                "target_username",
                "Organization memberships cannot also target a user.",
            ),
            (fits_user | {"target_kind": "team"}, "target_kind", "Select a valid membership target type."),
            (fits_user | {"starts_on": "2027-01-02"}, "starts_on", "Start date cannot be later than expiration date."),
            (
                fits_user | {"membership_type": sponsorship.pk},
                "membership_type",
                "This membership type cannot be assigned to users.",
            ),
            (
                fits_organization | {"membership_type": individual.pk},
                "membership_type",
                "This membership type cannot be assigned to organizations.",
            ),
        )
        login_as_freeipa(self.client, "alice")

        for data, field, error in cases:
            with self.subTest(error=error), patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
                response = self.client.post(
                    reverse("admin:core_membership_add"),
                    data={"starts_on": "2027-01-01", "expires_on": "2027-01-01"} | data,
                )

                self.assertIn(error, response.context["adminform"].form.errors[field])

        self.assertFalse(Membership.objects.exists())

    def test_the_add_and_change_pages_refuse_what_the_administrator_may_not_do(self) -> None:
        from core.models import Membership

        membership = self._sponsorship_to_delete()
        membership_admin = admin.site._registry[Membership]
        change_url = reverse("admin:core_membership_change", args=[membership.pk])
        add_url = reverse("admin:core_membership_add")
        missing_url = reverse("admin:core_membership_change", args=[membership.pk + 1000])
        login_as_freeipa(self.client, "alice")

        # (add, change, view) permissions, method, URL, expected status
        cases = (
            ((False, True, True), "get", add_url, 403),
            ((True, False, True), "post", change_url, 403),
            ((True, False, False), "get", change_url, 403),
            ((True, True, True), "get", missing_url, 302),
            ((True, True, True), "get", f"{change_url}?_to_field=dues_usd", 400),
        )
        for (add, change, view), method, url, status in cases:
            with (
                self.subTest(permissions=(add, change, view), method=method, url=url),
                patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
                patch.object(membership_admin, "has_add_permission", return_value=add),
                patch.object(membership_admin, "has_change_permission", return_value=change),
                patch.object(membership_admin, "has_view_permission", return_value=view),
            ):
                response = getattr(self.client, method)(url)

                self.assertEqual(response.status_code, status)

        with patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
            response = self.client.get(reverse("admin:core_membership_target_user_search"), {"q": "  "})
        self.assertEqual(response.json(), {"results": []})

    def test_a_type_keeps_its_group_when_freeipa_no_longer_offers_it(self) -> None:
        membership_type = self._create_membership_type(
            code="individual-basic", name="Basic", group_cn="alma-gone", category_id="individual", sort_order=10
        )
        login_as_freeipa(self.client, "alice")

        with (
            patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            response = self.client.get(reverse("admin:core_membershiptype_change", args=[membership_type.pk]))

        self.assertContains(response, '<option value="alma-gone" selected>alma-gone</option>', html=True)

    def _sponsorship_to_delete(self):
        from core.models import Membership, MembershipLog

        membership_type = self._create_membership_type(
            code="gold-sponsor", name="Gold Sponsor", group_cn="alma-gold-sponsor", category_id="sponsorship", sort_order=5,
        )
        organization = self._create_organization(name="Leaving Org")
        MembershipLog.create_for_approval(actor_username="reviewer", membership_type=membership_type, target_organization=organization)
        return Membership.objects.get(target_organization=organization)

    def _delete_in_admin(self, membership, *, revoked: bool):
        login_as_freeipa(self.client, "alice")
        with (
            patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
            patch("core.membership.revoke_membership_group_access", return_value=revoked) as revoke_mock,
        ):
            response = self.client.post(reverse("admin:core_membership_delete", args=[membership.pk]), data={"post": "yes"})
        return response, revoke_mock

    def test_admin_delete_terminates_the_membership_like_the_committee(self) -> None:
        from core.models import Membership, MembershipLog

        membership = self._sponsorship_to_delete()

        response, revoke_mock = self._delete_in_admin(membership, revoked=True)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(revoke_mock.call_args.args[0].pk, membership.pk)
        self.assertFalse(Membership.objects.filter(pk=membership.pk).exists())
        self.assertEqual(
            list(MembershipLog.objects.filter(action=MembershipLog.Action.terminated).values_list("actor_username", "membership_type_id")),
            [("alice", "gold-sponsor")],
        )

    def test_admin_delete_keeps_the_membership_when_freeipa_access_stays(self) -> None:
        from core.models import Membership, MembershipLog

        membership = self._sponsorship_to_delete()

        response, _revoke_mock = self._delete_in_admin(membership, revoked=False)

        self.assertRedirects(response, reverse("admin:core_membership_change", args=[membership.pk]), fetch_redirect_response=False)
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())
        self.assertFalse(MembershipLog.objects.filter(action=MembershipLog.Action.terminated).exists())

    def test_membership_admin_has_no_bulk_delete(self) -> None:
        self._sponsorship_to_delete()
        login_as_freeipa(self.client, "alice")

        with patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
            response = self.client.get(reverse("admin:core_membership_changelist"))

        # Each termination revokes FreeIPA access and may fail on its own; a bulk delete can't say which did.
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'value="delete_selected"')

    def _assert_recorded_as_approved_request(self, approved_log, *, actor: str, at: datetime.datetime) -> None:
        """Direct grants still get a request, so notes always have one to attach to."""
        from post_office.models import Email

        from core.models import MembershipRequest

        membership_request = approved_log.membership_request
        self.assertIsNotNone(membership_request)
        self.assertEqual(membership_request.status, MembershipRequest.Status.approved)
        self.assertEqual(membership_request.membership_type_id, approved_log.membership_type_id)
        self.assertEqual(membership_request.decided_by_username, actor)
        self.assertEqual((membership_request.requested_at, membership_request.decided_at), (at, at))
        self.assertFalse(Email.objects.exists())

    def test_admin_can_create_user_membership_and_logs_side_effects(self) -> None:
        from core.models import Membership, MembershipLog, MembershipType

        MembershipType.objects.update_or_create(
            code="individual-basic",
            defaults={
                "name": "Individual Basic",
                "group_cn": "alma-individual-basic",
                "category_id": "individual",
                "sort_order": 10,
                "enabled": True,
            },
        )

        login_as_freeipa(self.client, "alice")

        with (
            patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_to_group,
            patch("core.membership_request_workflow.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("admin:core_membership_add"),
                    data={
                        "target_kind": "user",
                        "target_username": "bob",
                        "target_organization": "",
                        "membership_type": "individual-basic",
                        "starts_on": "2026-01-10",
                        "expires_on": "2026-04-15",
                        "_save": "Save",
                    },
                    follow=False,
                )

        self.assertEqual(response.status_code, 302)

        membership = Membership.objects.get(target_username="bob", membership_type_id="individual-basic")
        self.assertEqual(membership.created_at, datetime.datetime(2026, 1, 10, 0, 0, tzinfo=datetime.UTC))
        self.assertEqual(membership.expires_at, datetime.datetime(2026, 4, 15, 23, 59, 59, tzinfo=datetime.UTC))

        approved_log = MembershipLog.objects.get(
            target_username="bob",
            membership_type_id="individual-basic",
            action=MembershipLog.Action.approved,
        )
        self.assertEqual(approved_log.created_at, datetime.datetime(2026, 1, 10, 0, 0, tzinfo=datetime.UTC))

        expiry_log = MembershipLog.objects.get(
            target_username="bob",
            membership_type_id="individual-basic",
            action=MembershipLog.Action.expiry_changed,
        )
        self.assertEqual(expiry_log.expires_at, datetime.datetime(2026, 4, 15, 23, 59, 59, tzinfo=datetime.UTC))
        self._assert_recorded_as_approved_request(approved_log, actor="alice", at=datetime.datetime(2026, 1, 10, 0, 0, tzinfo=datetime.UTC))

        add_to_group.assert_called_once()

        ContentType.objects.clear_cache()
        ContentType.objects.get_for_model(Membership)

        from django.contrib.auth import get_user_model

        shadow_user = get_user_model().objects.get(username="alice")
        entry = LogEntry.objects.order_by("-action_time").first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.user_id, shadow_user.pk)
        self.assertEqual(entry.action_flag, ADDITION)
        self.assertEqual(entry.object_id, str(membership.pk))

    def test_membership_admin_add_renders_searchable_target_username_control(self) -> None:
        self._create_membership_type(
            code="individual-basic",
            name="Individual Basic",
            group_cn="alma-individual-basic",
            category_id="individual",
            sort_order=10,
        )
        login_as_freeipa(self.client, "alice")

        with patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
            response = self.client.get(reverse("admin:core_membership_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="target_username"')
        self.assertContains(response, 'alx-select2')
        self.assertContains(response, 'data-ajax-url="../target-user-search/"')
        self.assertContains(response, "admin/js/vendor/select2/select2.full.js")
        self.assertContains(response, "core/js/admin_select2_ajax_init.js")

        html = response.content.decode("utf-8")
        self.assertLess(
            html.index("admin/js/vendor/select2/select2.full.js"),
            html.index("core/js/admin_select2_ajax_init.js"),
        )

    def test_membership_admin_target_user_search_returns_matching_freeipa_users(self) -> None:
        login_as_freeipa(self.client, "alice")
        bob = FreeIPAUser("bob", {"uid": ["bob"], "displayname": ["Bob Example"], "memberof_group": []})
        bobby = FreeIPAUser("bobby", {"uid": ["bobby"], "memberof_group": []})
        helper_calls: list[dict[str, object]] = []

        def fake_search_freeipa_users(
            *,
            query: str,
            limit: int,
            exclude_usernames=None,
        ) -> list[FreeIPAUser]:
            helper_calls.append(
                {
                    "query": query,
                    "limit": limit,
                    "exclude_usernames": exclude_usernames,
                }
            )
            return [bob, bobby]

        with patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
            with patch("core.admin.memberships.search_freeipa_users", side_effect=fake_search_freeipa_users):
                response = self.client.get(reverse("admin:core_membership_target_user_search"), {"q": "bo"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "results": [
                    {"id": "bob", "text": "Bob Example (bob)"},
                    {"id": "bobby", "text": "bobby"},
                ]
            },
        )
        self.assertEqual(
            helper_calls,
            [
                {
                    "query": "bo",
                    "limit": 20,
                    "exclude_usernames": None,
                }
            ],
        )

    def test_membership_admin_target_user_search_requires_add_permission(self) -> None:
        from core.models import Membership

        login_as_freeipa(self.client, "alice")
        membership_admin = admin.site._registry[Membership]

        with (
            patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
            patch.object(membership_admin, "has_add_permission", return_value=False),
            patch.object(membership_admin, "has_change_permission", return_value=True),
        ):
            response = self.client.get(reverse("admin:core_membership_target_user_search"), {"q": "bo"})

        self.assertEqual(response.status_code, 403)

    def test_membership_admin_change_keeps_target_username_as_disabled_non_search_input(self) -> None:
        from core.models import Membership, MembershipLog

        membership_type = self._create_membership_type(
            code="individual-basic",
            name="Individual Basic",
            group_cn="alma-individual-basic",
            category_id="individual",
            sort_order=10,
        )
        MembershipLog.create_for_approval(
            actor_username="reviewer",
            membership_type=membership_type,
            approved_at=datetime.datetime(2026, 1, 10, 0, 0, tzinfo=datetime.UTC),
            target_username="bob",
        )
        membership = Membership.objects.get(target_username="bob", membership_type=membership_type)
        login_as_freeipa(self.client, "alice")

        with patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
            response = self.client.get(reverse("admin:core_membership_change", args=[membership.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="target_username"')
        self.assertContains(response, 'value="bob"')
        self.assertRegex(
            response.content.decode("utf-8"),
            re.compile(r'<input[^>]*name="target_username"[^>]*disabled[^>]*>'),
        )
        self.assertNotContains(response, 'name="target_username"></select>')
        self.assertNotContains(response, 'name="target_username" class="alx-select2"')

    def test_admin_can_create_sponsorship_membership_and_syncs_representative(self) -> None:
        from core.models import Membership, MembershipLog, MembershipType, Organization

        membership_type, _created = MembershipType.objects.update_or_create(
            code="gold-sponsor",
            defaults={
                "name": "Gold Sponsor",
                "group_cn": "alma-gold-sponsor",
                "category_id": "sponsorship",
                "sort_order": 5,
                "enabled": True,
            },
        )
        organization = Organization.objects.create(
            name="Example Org",
            representative="carol",
            country_code="US",
            business_contact_name="Business Contact",
            business_contact_email="biz@example.org",
            pr_marketing_contact_name="PR Contact",
            pr_marketing_contact_email="pr@example.org",
            technical_contact_name="Tech Contact",
            technical_contact_email="tech@example.org",
            website="https://example.org/",
            website_logo="https://example.org/logo.svg",
        )

        login_as_freeipa(self.client, "alice")

        with (
            patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
            patch(
                "core.membership_request_workflow.sync_organization_representative_membership_groups"
            ) as sync_groups,
            patch("core.membership_request_workflow.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("admin:core_membership_add"),
                    data={
                        "target_kind": "organization",
                        "target_username": "",
                        "target_organization": str(organization.pk),
                        "membership_type": membership_type.pk,
                        "starts_on": "2026-02-01",
                        "expires_on": "2026-08-31",
                        "_save": "Save",
                    },
                    follow=False,
                )

        self.assertEqual(response.status_code, 302)

        membership = Membership.objects.get(target_organization=organization, membership_type=membership_type)
        self.assertEqual(membership.created_at, datetime.datetime(2026, 2, 1, 0, 0, tzinfo=datetime.UTC))
        self.assertEqual(membership.expires_at, datetime.datetime(2026, 8, 31, 23, 59, 59, tzinfo=datetime.UTC))

        approved_log = MembershipLog.objects.get(
            target_organization=organization,
            membership_type=membership_type,
            action=MembershipLog.Action.approved,
        )
        self.assertTrue(
            MembershipLog.objects.filter(
                target_organization=organization,
                membership_type=membership_type,
                action=MembershipLog.Action.expiry_changed,
            ).exists()
        )
        self._assert_recorded_as_approved_request(approved_log, actor="alice", at=datetime.datetime(2026, 2, 1, 0, 0, tzinfo=datetime.UTC))

        sync_groups.assert_called_once()

    def test_admin_can_edit_sponsorship_membership_dates_and_logs_audit_entries(self) -> None:
        from core.models import Membership, MembershipLog

        membership_type = self._create_membership_type(
            code="gold-sponsor",
            name="Gold Sponsor",
            group_cn="alma-gold-sponsor",
            category_id="sponsorship",
            sort_order=5,
        )
        organization = self._create_organization(name="Date Edit Org")

        # Relative to today: an already-expired membership starts a new term on any change.
        today = datetime.datetime.now(datetime.UTC).date()
        original_start = datetime.datetime.combine(today - datetime.timedelta(days=400), datetime.time.min, tzinfo=datetime.UTC)
        original_end = datetime.datetime.combine(today + datetime.timedelta(days=200), datetime.time(23, 59, 59), tzinfo=datetime.UTC)
        new_start = original_start + datetime.timedelta(days=40)
        new_end = original_end + datetime.timedelta(days=20)
        approved_log = MembershipLog.create_for_approval(
            actor_username="reviewer",
            membership_type=membership_type,
            approved_at=original_start,
            target_organization=organization,
        )
        MembershipLog.objects.filter(pk=approved_log.pk).update(created_at=original_start, expires_at=original_end)
        membership = Membership.objects.get(target_organization=organization, membership_type=membership_type)
        original_membership_pk = membership.pk
        Membership.objects.filter(pk=membership.pk).update(created_at=original_start, expires_at=original_end)
        membership.refresh_from_db()

        login_as_freeipa(self.client, "alice")

        with patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
            response = self.client.post(
                reverse("admin:core_membership_change", args=[membership.pk]),
                data={
                    "target_kind": "organization",
                    "target_username": "",
                    "target_organization": str(organization.pk),
                    "membership_type": membership_type.pk,
                    "starts_on": new_start.date().isoformat(),
                    "expires_on": new_end.date().isoformat(),
                    "_save": "Save",
                },
                follow=False,
            )

        self.assertEqual(response.status_code, 302)

        membership = Membership.objects.get(target_organization=organization, membership_type=membership_type)
        self.assertEqual(membership.created_at, new_start)
        self.assertEqual(membership.expires_at, new_end)
        self.assertEqual(membership.pk, original_membership_pk)

        approved_log.refresh_from_db()
        self.assertEqual(approved_log.created_at, new_start)

        expiry_log = MembershipLog.objects.filter(
            target_organization=organization,
            membership_type=membership_type,
            action=MembershipLog.Action.expiry_changed,
        ).latest("created_at")
        self.assertEqual(expiry_log.expires_at, new_end)

        ContentType.objects.clear_cache()
        ContentType.objects.get_for_model(Membership)
        entry = LogEntry.objects.order_by("-action_time").first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.action_flag, CHANGE)
        self.assertEqual(entry.object_id, str(membership.pk))

    def test_admin_add_surfaces_workflow_validation_error_as_non_field_error(self) -> None:
        membership_type = self._create_membership_type(
            code="gold-sponsor",
            name="Gold Sponsor",
            group_cn="alma-gold-sponsor",
            category_id="sponsorship",
            sort_order=5,
        )
        organization = self._create_organization()

        login_as_freeipa(self.client, "alice")

        with (
            patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
            patch(
                "core.membership_request_workflow.missing_required_agreements_for_user_in_group",
                return_value=["coc"],
            ),
        ):
            response = self.client.post(
                reverse("admin:core_membership_add"),
                data={
                    "target_kind": "organization",
                    "target_username": "",
                    "target_organization": str(organization.pk),
                    "membership_type": membership_type.pk,
                    "starts_on": "2026-02-01",
                    "expires_on": "2026-08-31",
                    "_save": "Save",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Representative must sign required agreements before approval: coc")
        admin_form = response.context["adminform"].form
        self.assertEqual(
            admin_form.non_field_errors(),
            ["Representative must sign required agreements before approval: coc"],
        )

    def test_admin_change_surfaces_workflow_validation_error_as_non_field_error(self) -> None:
        from core.models import Membership, MembershipLog

        membership_type = self._create_membership_type(
            code="individual-basic",
            name="Individual Basic",
            group_cn="alma-individual-basic",
            category_id="individual",
            sort_order=10,
        )

        starts_at = datetime.datetime(2025, 1, 1, 0, 0, tzinfo=datetime.UTC)
        approved_log = MembershipLog.create_for_approval(
            actor_username="reviewer",
            membership_type=membership_type,
            approved_at=starts_at,
            target_username="bob",
        )
        membership = Membership.objects.get(target_username="bob", membership_type=membership_type)
        MembershipLog.objects.filter(pk=approved_log.pk).delete()

        login_as_freeipa(self.client, "alice")

        with patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get):
            response = self.client.post(
                reverse("admin:core_membership_change", args=[membership.pk]),
                data={
                    "target_kind": "user",
                    "target_username": "bob",
                    "target_organization": "",
                    "membership_type": membership_type.pk,
                    "starts_on": "2025-02-05",
                    "expires_on": "2026-06-20",
                    "_save": "Save",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Unable to locate the approval log for the current membership term")
        admin_form = response.context["adminform"].form
        self.assertEqual(
            admin_form.non_field_errors(),
            ["Unable to locate the approval log for the current membership term"],
        )

    def test_admin_add_allows_same_category_org_replacement_through_workflow(self) -> None:
        from core.models import Membership, MembershipLog

        old_membership_type = self._create_membership_type(
            code="silver-sponsor",
            name="Silver Sponsor",
            group_cn="alma-silver-sponsor",
            category_id="sponsorship",
            sort_order=4,
        )
        new_membership_type = self._create_membership_type(
            code="gold-sponsor",
            name="Gold Sponsor",
            group_cn="alma-gold-sponsor",
            category_id="sponsorship",
            sort_order=5,
        )
        organization = self._create_organization(name="Replacement Org")
        MembershipLog.create_for_approval(
            actor_username="reviewer",
            membership_type=old_membership_type,
            approved_at=datetime.datetime(2026, 1, 1, 0, 0, tzinfo=datetime.UTC),
            target_organization=organization,
        )

        login_as_freeipa(self.client, "alice")

        with (
            patch.object(FreeIPAUser, "get", side_effect=self._freeipa_user_get),
            patch(
                "core.membership_request_workflow.sync_organization_representative_membership_groups"
            ) as sync_groups,
            patch("core.membership_request_workflow.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("admin:core_membership_add"),
                    data={
                        "target_kind": "organization",
                        "target_username": "",
                        "target_organization": str(organization.pk),
                        "membership_type": new_membership_type.pk,
                        "starts_on": "2026-02-01",
                        "expires_on": "2026-08-31",
                        "_save": "Save",
                    },
                )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Membership.objects.filter(target_organization=organization, membership_type=old_membership_type).exists()
        )
        replacement = Membership.objects.get(target_organization=organization, membership_type=new_membership_type)
        self.assertEqual(replacement.created_at, datetime.datetime(2026, 2, 1, 0, 0, tzinfo=datetime.UTC))
        self.assertEqual(replacement.expires_at, datetime.datetime(2026, 8, 31, 23, 59, 59, tzinfo=datetime.UTC))
        self.assertTrue(
            MembershipLog.objects.filter(
                target_organization=organization,
                membership_type=new_membership_type,
                action=MembershipLog.Action.approved,
            ).exists()
        )
        sync_groups.assert_called_once()