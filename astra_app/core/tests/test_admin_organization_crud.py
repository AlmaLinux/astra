
from unittest.mock import patch

from django.conf import settings
from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import FAR_FUTURE, ensure_core_categories, login_as_freeipa, patch_freeipa_users


class AdminOrganizationCRUDTests(TestCase):
    def setUp(self) -> None:
        ensure_core_categories()

    def _organization_change_payload(
        self,
        *,
        organization,
        representative: str,
        inline_rows: list[dict[str, str]],
    ) -> dict[str, str]:
        payload = {
            "name": organization.name,
            "business_contact_name": organization.business_contact_name,
            "business_contact_email": organization.business_contact_email,
            "business_contact_phone": organization.business_contact_phone,
            "pr_marketing_contact_name": organization.pr_marketing_contact_name,
            "pr_marketing_contact_email": organization.pr_marketing_contact_email,
            "pr_marketing_contact_phone": organization.pr_marketing_contact_phone,
            "technical_contact_name": organization.technical_contact_name,
            "technical_contact_email": organization.technical_contact_email,
            "technical_contact_phone": organization.technical_contact_phone,
            "website_logo": organization.website_logo,
            "website": organization.website,
            "street": organization.street,
            "city": organization.city,
            "state": organization.state,
            "postal_code": organization.postal_code,
            "country_code": organization.country_code,
            "status": organization.status,
            "representative": representative,
            "memberships-TOTAL_FORMS": str(len(inline_rows)),
            "memberships-INITIAL_FORMS": str(len(inline_rows)),
            "memberships-MIN_NUM_FORMS": "0",
            "memberships-MAX_NUM_FORMS": "1000",
            "_save": "Save",
        }

        for index, row in enumerate(inline_rows):
            for key, value in row.items():
                payload[f"memberships-{index}-{key}"] = value

        return payload

    def test_admin_can_create_organization_with_representatives_and_is_logged(self) -> None:
        from core.models import MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
            },
        )

        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        rep_user = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin_user),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, rep_user]),
        ):
            url = reverse("admin:core_organization_add")
            resp = self.client.post(
                url,
                data={
                    "name": "AlmaLinux",
                    "business_contact_name": "Business Person",
                    "business_contact_email": "contact@almalinux.org",
                    "pr_marketing_contact_name": "PR Person",
                    "pr_marketing_contact_email": "pr@almalinux.org",
                    "technical_contact_name": "Tech Person",
                    "technical_contact_email": "tech@almalinux.org",
                    "website_logo": "https://example.com/logo-options",
                    "website": "https://almalinux.org/",
                    "notes": "Internal notes",
                    "representative": "bob",
                    # MembershipInline management form (no inline rows).
                    "memberships-TOTAL_FORMS": "0",
                    "memberships-INITIAL_FORMS": "0",
                    "memberships-MIN_NUM_FORMS": "0",
                    "memberships-MAX_NUM_FORMS": "1000",
                    "_save": "Save",
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 302)
        org = Organization.objects.get(name="AlmaLinux")
        self.assertEqual(org.name, "AlmaLinux")
        self.assertEqual(org.representative, "bob")

        ContentType.objects.clear_cache()
        ContentType.objects.get_for_model(Organization)

        from django.contrib.auth import get_user_model

        shadow_user = get_user_model().objects.get(username="alice")
        entry = LogEntry.objects.order_by("-action_time").first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.user_id, shadow_user.pk)
        self.assertEqual(entry.action_flag, ADDITION)
        self.assertEqual(entry.object_id, str(org.pk))

    def test_admin_can_create_unclaimed_organization_without_representative(self) -> None:
        from core.models import Organization

        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin_user),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user]),
        ):
            response = self.client.post(
                reverse("admin:core_organization_add"),
                data={
                    "name": "Admin Unclaimed Org",
                    "business_contact_name": "Business Person",
                    "business_contact_email": "contact@example.org",
                    "pr_marketing_contact_name": "PR Person",
                    "pr_marketing_contact_email": "pr@example.org",
                    "technical_contact_name": "Tech Person",
                    "technical_contact_email": "tech@example.org",
                    "website_logo": "https://example.org/logo-options",
                    "website": "https://example.org/",
                    "notes": "Internal notes",
                    "status": Organization.Status.unclaimed,
                    "representative": "",
                    # MembershipInline management form (no inline rows).
                    "memberships-TOTAL_FORMS": "0",
                    "memberships-INITIAL_FORMS": "0",
                    "memberships-MIN_NUM_FORMS": "0",
                    "memberships-MAX_NUM_FORMS": "1000",
                    "_save": "Save",
                },
                follow=False,
            )

        self.assertEqual(response.status_code, 302)
        organization = Organization.objects.get(name="Admin Unclaimed Org")
        self.assertEqual(organization.representative, "")
        self.assertEqual(organization.status, Organization.Status.unclaimed)
        self.assertTrue(organization.claim_secret)

    def test_admin_generate_claim_url_action_for_unclaimed_org(self) -> None:
        from core.models import Organization

        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin_user):
            organization = Organization.objects.create(name="Unclaimed Org")

            response = self.client.post(
                reverse("admin:core_organization_changelist"),
                data={
                    "action": "generate_claim_url",
                    "_selected_action": [str(organization.pk)],
                },
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"{settings.PUBLIC_BASE_URL}/organizations/claim/")

    def test_admin_change_representative_transfers_active_sponsorship_groups(self) -> None:
        from core.models import Membership, MembershipLog, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )

        organization = Organization.objects.create(
            name="Admin Existing Org",
            representative="bob",
            country_code="US",
            business_contact_name="Business Person",
            business_contact_email="contact@example.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@example.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@example.org",
            website_logo="https://example.org/logo-options",
            website="https://example.org/",
        )
        membership = Membership.objects.create(
            target_organization=organization,
            membership_type_id="gold",
            expires_at=FAR_FUTURE,
        )

        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        old_rep = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": ["almalinux-gold"]})
        new_rep = FreeIPAUser("carol", {"uid": ["carol"], "memberof_group": []})

        # As a browser posts it: the existing row's type is disabled, so it is not sent, and an
        # extra row that was added but left empty is.
        payload = self._organization_change_payload(
            organization=organization,
            representative="carol",
            inline_rows=[
                {
                    "id": str(membership.pk),
                    "target_organization": str(organization.pk),
                    # AdminSplitDateTime posts the date and time separately; this is FAR_FUTURE.
                    "expires_at_0": "2099-01-01",
                    "expires_at_1": "00:00:00",
                },
                {"id": "", "target_organization": str(organization.pk), "membership_type": ""},
            ],
        )
        payload["memberships-INITIAL_FORMS"] = "1"
        payload["name"] = "Admin Renamed Org"

        with (
            patch_freeipa_users(admin_user, old_rep, new_rep),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, old_rep, new_rep]),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock,
        ):
            response = self.client.post(
                reverse("admin:core_organization_change", args=[organization.pk]),
                data=payload,
                follow=False,
            )

        self.assertEqual(response.status_code, 302)
        organization.refresh_from_db()
        self.assertEqual(organization.representative, "carol")
        # The other fields of the same save are stored as well as the representative.
        self.assertEqual(organization.name, "Admin Renamed Org")
        remove_mock.assert_called_once()
        _, remove_kwargs = remove_mock.call_args
        self.assertEqual(remove_kwargs["group_name"], "almalinux-gold")
        add_mock.assert_called_once()
        _, add_kwargs = add_mock.call_args
        self.assertEqual(add_kwargs["group_name"], "almalinux-gold")
        # Admin edits must reach the membership log like every other representative change.
        self.assertEqual(
            list(
                MembershipLog.objects.filter(action=MembershipLog.Action.representative_changed).values_list(
                    "actor_username", "old_representative", "new_representative"
                )
            ),
            [("alice", "bob", "carol")],
        )

    def test_admin_change_representative_and_sponsorship_inline_requires_separate_saves(self) -> None:
        from core.models import Membership, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={
                "name": "Silver Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "almalinux-silver",
            },
        )

        organization = Organization.objects.create(
            name="Admin Mixed Save Org",
            representative="bob",
            country_code="US",
            business_contact_name="Business Person",
            business_contact_email="contact@example.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@example.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@example.org",
            website_logo="https://example.org/logo-options",
            website="https://example.org/",
        )
        membership = Membership.objects.create(
            target_organization=organization,
            membership_type_id="gold",
            expires_at=FAR_FUTURE,
        )

        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        old_rep = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": ["almalinux-gold"]})
        new_rep = FreeIPAUser("carol", {"uid": ["carol"], "memberof_group": []})

        payload = self._organization_change_payload(
            organization=organization,
            representative="carol",
            inline_rows=[
                {
                    "id": str(membership.pk),
                    "target_organization": str(organization.pk),
                    "membership_type": "silver",
                    # AdminSplitDateTime posts the date and time separately; this is FAR_FUTURE.
                    "expires_at_0": "2099-01-01",
                    "expires_at_1": "00:00:00",
                }
            ],
        )

        with (
            patch_freeipa_users(admin_user, old_rep, new_rep),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, old_rep, new_rep]),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock,
        ):
            response = self.client.post(
                reverse("admin:core_organization_change", args=[organization.pk]),
                data=payload,
                follow=False,
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Change the representative and sponsorship memberships in separate saves.")
        organization.refresh_from_db()
        membership.refresh_from_db()
        self.assertEqual(organization.representative, "bob")
        self.assertEqual(membership.membership_type_id, "gold")
        remove_mock.assert_not_called()
        add_mock.assert_not_called()

    def test_admin_inline_failure_after_representative_change_does_not_sync_freeipa(self) -> None:
        from core.models import Membership, MembershipType, Organization

        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold Sponsor Member",
                "category_id": "sponsorship",
                "sort_order": 1,
                "enabled": True,
                "group_cn": "almalinux-gold",
            },
        )
        MembershipType.objects.update_or_create(
            code="contributor-basic",
            defaults={
                "name": "Contributor Basic",
                "category_id": "mirror",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "",
            },
        )
        MembershipType.objects.update_or_create(
            code="contributor-plus",
            defaults={
                "name": "Contributor Plus",
                "category_id": "mirror",
                "sort_order": 3,
                "enabled": True,
                "group_cn": "",
            },
        )

        organization = Organization.objects.create(
            name="Admin Inline Failure Org",
            representative="bob",
            country_code="US",
            business_contact_name="Business Person",
            business_contact_email="contact@example.org",
            pr_marketing_contact_name="PR Person",
            pr_marketing_contact_email="pr@example.org",
            technical_contact_name="Tech Person",
            technical_contact_email="tech@example.org",
            website_logo="https://example.org/logo-options",
            website="https://example.org/",
        )
        sponsorship_membership = Membership.objects.create(
            target_organization=organization,
            membership_type_id="gold",
            expires_at=FAR_FUTURE,
        )
        contributor_membership = Membership.objects.create(
            target_organization=organization,
            membership_type_id="contributor-basic",
            expires_at=FAR_FUTURE,
        )

        login_as_freeipa(self.client, "alice")

        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        old_rep = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": ["almalinux-gold"]})
        new_rep = FreeIPAUser("carol", {"uid": ["carol"], "memberof_group": []})

        payload = self._organization_change_payload(
            organization=organization,
            representative="carol",
            inline_rows=[
                {
                    "id": str(sponsorship_membership.pk),
                    "target_organization": str(organization.pk),
                    "membership_type": "gold",
                    # AdminSplitDateTime posts the date and time separately; this is FAR_FUTURE.
                    "expires_at_0": "2099-01-01",
                    "expires_at_1": "00:00:00",
                },
                {
                    "id": str(contributor_membership.pk),
                    "target_organization": str(organization.pk),
                    "membership_type": "contributor-basic",
                    # AdminSplitDateTime posts the date and time separately; this is FAR_FUTURE.
                    "expires_at_0": "2099-01-01",
                    "expires_at_1": "00:00:00",
                },
                {
                    "id": "",
                    "target_organization": str(organization.pk),
                    "membership_type": "contributor-plus",
                    # AdminSplitDateTime posts the date and time separately; this is FAR_FUTURE.
                    "expires_at_0": "2099-01-01",
                    "expires_at_1": "00:00:00",
                },
            ],
        )
        payload["memberships-TOTAL_FORMS"] = "3"
        payload["memberships-INITIAL_FORMS"] = "2"

        with (
            patch_freeipa_users(admin_user, old_rep, new_rep),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, old_rep, new_rep]),
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock,
            # Inline grants run before the representative transition; a failing one must stop it.
            patch("core.admin.organizations.grant_direct_membership", side_effect=ValidationError("grant failed")),
        ):
            response = self.client.post(
                reverse("admin:core_organization_change", args=[organization.pk]),
                data=payload,
                follow=False,
            )

        self.assertEqual(response.status_code, 302)
        organization.refresh_from_db()
        self.assertEqual(organization.representative, "bob")
        self.assertEqual(
            Membership.objects.filter(
                target_organization=organization,
                membership_type_id="contributor-plus",
            ).count(),
            0,
        )
        remove_mock.assert_not_called()
        add_mock.assert_not_called()

    def _post_inline(
        self,
        organization,
        inline_rows: list[dict[str, str]],
        *,
        initial_forms: int,
        representative: str | None = None,
    ) -> object:
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        rep = FreeIPAUser("bob", {"uid": ["bob"], "memberof_group": []})
        new_rep = FreeIPAUser("carol", {"uid": ["carol"], "memberof_group": []})
        payload = self._organization_change_payload(
            organization=organization,
            representative=organization.representative if representative is None else representative,
            inline_rows=inline_rows,
        )
        payload["memberships-INITIAL_FORMS"] = str(initial_forms)
        login_as_freeipa(self.client, "alice")
        with (
            patch_freeipa_users(admin_user, rep, new_rep),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user, rep, new_rep]),
            self.captureOnCommitCallbacks(execute=True),
        ):
            return self.client.post(reverse("admin:core_organization_change", args=[organization.pk]), data=payload)

    def _inline_org(self) -> tuple[object, object, object]:
        from core.models import Membership, MembershipType, Organization

        gold, _ = MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold Sponsor Member", "category_id": "sponsorship", "enabled": True, "group_cn": "almalinux-gold"},
        )
        organization = Organization.objects.create(
            name="Inline Org",
            representative="bob",
            country_code="US",
            business_contact_name="Business Person",
            business_contact_email="contact@example.org",
            website_logo="https://example.org/logo-options",
            website="https://example.org/",
        )
        membership = Membership.objects.create(target_organization=organization, membership_type=gold, expires_at=FAR_FUTURE)
        return organization, gold, membership

    def _inline_row(self, *, membership_id: str, organization, membership_type: str, expires_on: str) -> dict[str, str]:
        return {
            "id": membership_id,
            "target_organization": str(organization.pk),
            "membership_type": membership_type,
            "expires_at_0": expires_on,
            "expires_at_1": "00:00:00",
        }

    def test_inline_expiry_edit_is_logged_like_any_other_expiry_change(self) -> None:
        import datetime

        from core.models import Membership, MembershipLog

        organization, _gold, membership = self._inline_org()

        response = self._post_inline(
            organization,
            [self._inline_row(membership_id=str(membership.pk), organization=organization, membership_type="gold", expires_on="2099-06-01")],
            initial_forms=1,
        )

        self.assertEqual(response.status_code, 302)
        new_expiry = datetime.datetime(2099, 6, 1, tzinfo=datetime.UTC)
        self.assertEqual(Membership.objects.get(pk=membership.pk).expires_at, new_expiry)
        self.assertEqual(
            list(MembershipLog.objects.values_list("action", "actor_username", "previous_expires_at", "expires_at")),
            [(MembershipLog.Action.expiry_changed, "alice", FAR_FUTURE, new_expiry)],
        )

    def test_inline_new_row_is_granted_like_an_admin_membership(self) -> None:
        import datetime

        from core.models import Membership, MembershipLog, MembershipRequest, MembershipType

        organization, _gold, membership = self._inline_org()
        MembershipType.objects.update_or_create(
            code="mirror",
            defaults={"name": "Mirror", "category_id": "mirror", "enabled": True, "group_cn": ""},
        )

        response = self._post_inline(
            organization,
            [
                self._inline_row(membership_id=str(membership.pk), organization=organization, membership_type="gold", expires_on="2099-01-01"),
                self._inline_row(membership_id="", organization=organization, membership_type="mirror", expires_on="2099-06-01"),
            ],
            initial_forms=1,
        )

        self.assertEqual(response.status_code, 302)
        mirror = Membership.objects.get(target_organization=organization, membership_type_id="mirror")
        self.assertEqual(mirror.expires_at, datetime.datetime(2099, 6, 1, tzinfo=datetime.UTC))
        # A direct grant: an approved request owns its history, and the log says who granted it.
        self.assertTrue(
            MembershipRequest.objects.filter(
                requested_organization=organization, membership_type_id="mirror", status=MembershipRequest.Status.approved,
            ).exists()
        )
        self.assertEqual(
            list(MembershipLog.objects.filter(membership_type_id="mirror").order_by("pk").values_list("action", "actor_username")),
            [(MembershipLog.Action.approved, "alice"), (MembershipLog.Action.expiry_changed, "alice")],
        )

    def test_inline_delete_terminates_and_revokes_group_access(self) -> None:
        from core.models import Membership, MembershipLog

        organization, _gold, membership = self._inline_org()
        row = self._inline_row(membership_id=str(membership.pk), organization=organization, membership_type="gold", expires_on="2099-01-01")

        with patch("core.membership.revoke_membership_group_access", return_value=False):
            refused = self._post_inline(organization, [{**row, "DELETE": "on"}], initial_forms=1)

        # Never record a termination while FreeIPA still grants access.
        self.assertEqual(refused.status_code, 302)
        self.assertTrue(Membership.objects.filter(pk=membership.pk).exists())
        self.assertFalse(MembershipLog.objects.exists())

        with patch("core.membership.revoke_membership_group_access", return_value=True) as revoke_mock:
            response = self._post_inline(organization, [{**row, "DELETE": "on"}], initial_forms=1)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(revoke_mock.call_args.args[0].pk, membership.pk)
        self.assertFalse(Membership.objects.filter(pk=membership.pk).exists())
        self.assertEqual(
            list(MembershipLog.objects.values_list("action", "actor_username", "membership_type_id")),
            [(MembershipLog.Action.terminated, "alice", "gold")],
        )

    def test_inline_cannot_change_an_existing_rows_type(self) -> None:
        from core.models import Membership, MembershipLog, MembershipType

        organization, _gold, membership = self._inline_org()
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={"name": "Silver Sponsor Member", "category_id": "sponsorship", "enabled": True, "group_cn": "almalinux-silver"},
        )

        # A tier change is an approval of another type (FreeIPA groups, dues), which the inline can't do.
        self._post_inline(
            organization,
            [self._inline_row(membership_id=str(membership.pk), organization=organization, membership_type="silver", expires_on="2099-01-01")],
            initial_forms=1,
        )

        self.assertEqual(Membership.objects.get(pk=membership.pk).membership_type_id, "gold")
        self.assertFalse(MembershipLog.objects.exists())

    def test_representative_change_is_refused_with_any_other_sponsorship_edit(self) -> None:
        from core.models import Membership, MembershipLog, MembershipType

        organization, _gold, membership = self._inline_org()
        MembershipType.objects.update_or_create(
            code="silver",
            defaults={"name": "Silver Sponsor Member", "category_id": "sponsorship", "enabled": True, "group_cn": "almalinux-silver"},
        )
        row = self._inline_row(membership_id=str(membership.pk), organization=organization, membership_type="gold", expires_on="2099-01-01")
        del row["membership_type"]  # Disabled for an existing row, so a browser does not post it.
        cases = {
            "terminate": [{**row, "DELETE": "on"}],
            "new expiry": [{**row, "expires_at_0": "2099-06-01"}],
            "unreadable expiry": [{**row, "expires_at_0": "soon"}],
            "new sponsorship": [
                row,
                self._inline_row(membership_id="", organization=organization, membership_type="silver", expires_on="2099-01-01"),
            ],
            # The row was removed (expiry cleanup, another admin) after the page was loaded.
            "stale row": [{**row, "id": str(membership.pk + 1000), "membership_type": "gold"}],
        }

        for label, rows in cases.items():
            with self.subTest(label):
                response = self._post_inline(organization, rows, initial_forms=1, representative="carol")

                self.assertEqual(response.status_code, 200)
                if label != "stale row":
                    self.assertContains(response, "Change the representative and sponsorship memberships in separate saves.")
                organization.refresh_from_db()
                self.assertEqual(organization.representative, "bob")
                self.assertEqual(Membership.objects.get().expires_at, FAR_FUTURE)
                self.assertFalse(MembershipLog.objects.exists())

    def test_inline_refuses_an_individual_membership_type(self) -> None:
        from core.models import Membership, MembershipType

        organization, _gold, membership = self._inline_org()
        MembershipType.objects.update_or_create(
            code="individual",
            defaults={"name": "Individual", "category_id": "contributor", "enabled": True, "group_cn": ""},
        )

        response = self._post_inline(
            organization,
            [
                self._inline_row(membership_id=str(membership.pk), organization=organization, membership_type="gold", expires_on="2099-01-01"),
                self._inline_row(membership_id="", organization=organization, membership_type="individual", expires_on="2099-06-01"),
            ],
            initial_forms=1,
        )

        self.assertContains(response, "This membership type cannot be assigned to organizations.")
        self.assertEqual(list(Membership.objects.values_list("membership_type_id", flat=True)), ["gold"])

    def _change_representative_through_fake_freeipa(self, *, refuse: str = "", race: bool = False) -> tuple[object, ...]:
        from core.models import Organization

        organization, _gold, _membership = self._inline_org()
        row = self._inline_row(membership_id=str(_membership.pk), organization=organization, membership_type="gold", expires_on="2099-01-01")
        del row["membership_type"]
        payload = self._organization_change_payload(organization=organization, representative="carol", inline_rows=[row])
        login_as_freeipa(self.client, "alice")
        with fake_freeipa_client() as freeipa:
            freeipa.add_user("alice")
            freeipa.add_user("bob")
            freeipa.add_user("carol")
            freeipa.add_group("admins", members=["alice"])
            freeipa.add_group("almalinux-gold", members=["bob"])
            if refuse:
                freeipa.failures[("group_add_member", refuse)] = "Insufficient access"
            if race:
                # Someone else makes carol a representative while FreeIPA is being updated.
                add_member = freeipa.group_add_member

                def add_member_after_competing_save(cn: str, **kwargs: object) -> object:
                    Organization.objects.create(name="Competing Org", representative="carol")
                    return add_member(cn, **kwargs)

                freeipa.group_add_member = add_member_after_competing_save
            response = self.client.post(
                reverse("admin:core_organization_change", args=[organization.pk]), data=payload, follow=True,
            )
            members = list(freeipa.groups["almalinux-gold"]["member_user"])
        organization.refresh_from_db()
        return response, organization, members

    def test_representative_change_that_freeipa_refuses_changes_nothing(self) -> None:
        response, organization, members = self._change_representative_through_fake_freeipa(refuse="carol")

        self.assertEqual(
            [str(message) for message in response.context["messages"]],
            ["Failed to update FreeIPA group membership for the representative."],
        )
        self.assertEqual(organization.representative, "bob")
        self.assertEqual(members, ["bob"])

    def test_representative_taken_during_the_save_is_reported_and_the_groups_restored(self) -> None:
        response, organization, members = self._change_representative_through_fake_freeipa(race=True)

        self.assertEqual(
            [str(message) for message in response.context["messages"]],
            ["That user is already the representative of another organization."],
        )
        self.assertEqual(organization.representative, "bob")
        self.assertEqual(members, ["bob"])

    def test_change_page_keeps_a_representative_freeipa_no_longer_lists(self) -> None:
        organization, _gold, _membership = self._inline_org()
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        login_as_freeipa(self.client, "alice")

        with patch_freeipa_users(admin_user), patch("core.freeipa.user.FreeIPAUser.all", return_value=[admin_user]):
            response = self.client.get(reverse("admin:core_organization_change", args=[organization.pk]))

        # Without the option the select would show "no representative" and saving would unclaim.
        self.assertContains(response, '<option value="bob" selected>bob</option>', html=True)

    def test_claim_url_action_gives_no_link_to_a_claimed_organization(self) -> None:
        from core.models import Organization

        claimed = Organization.objects.create(name="Claimed Org", representative="bob")
        unclaimed = Organization.objects.create(name="Free Org")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        login_as_freeipa(self.client, "alice")
        cases = {
            "mixed": ([claimed, unclaimed], ["Skipped 1 organization(s) because they are already claimed."], 1),
            "claimed only": (
                [claimed],
                ["Skipped 1 organization(s) because they are already claimed.", "No unclaimed organizations selected."],
                0,
            ),
        }

        for label, (selected, warnings, links) in cases.items():
            with self.subTest(label), patch_freeipa_users(admin_user):
                response = self.client.post(
                    reverse("admin:core_organization_changelist"),
                    data={"action": "generate_claim_url", "_selected_action": [str(org.pk) for org in selected]},
                    follow=True,
                )

                messages = [str(message) for message in response.context["messages"]]
                self.assertEqual([m for m in messages if "/organizations/claim/" not in m], warnings)
                claim_links = [m for m in messages if "/organizations/claim/" in m]
                self.assertEqual(len(claim_links), links)
                self.assertTrue(all(m.startswith("Free Org: ") for m in claim_links))
