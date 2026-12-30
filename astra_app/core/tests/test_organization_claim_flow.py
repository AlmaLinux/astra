from unittest.mock import patch

from django.conf import settings
from django.contrib.messages import get_messages
from django.db import IntegrityError
from django.db.models.query import QuerySet
from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.membership import FreeIPARepresentativeSyncJournal
from core.models import AccountInvitation, Membership, MembershipType, Organization
from core.organization_claim import make_organization_claim_token
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import FAR_FUTURE, ensure_core_categories, login_as_freeipa, patch_freeipa_users
from core.tokens import make_organization_claim_token as make_signed_claim_payload


class OrganizationClaimFlowTests(TestCase):
    def setUp(self) -> None:
        ensure_core_categories()

    def test_creating_org_without_representative_defaults_to_unclaimed_and_sets_claim_secret(self) -> None:
        organization = Organization.objects.create(name="Unclaimed Org")

        self.assertEqual(organization.representative, "")
        self.assertEqual(organization.status, Organization.Status.unclaimed)
        self.assertNotEqual(organization.claim_secret, "")

    def test_successful_claim_sets_representative_marks_active_and_rotates_secret(self) -> None:
        organization = Organization.objects.create(
            name="Claimable Org",
            business_contact_email="contact@claimable.example",
        )
        old_secret = organization.claim_secret
        token = make_organization_claim_token(organization)

        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with (
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
            patch("core.views_organizations.FreeIPAUser.get", return_value=alice),
        ):
            get_response = self.client.get(reverse("organization-claim", args=[token]))
            self.assertEqual(get_response.status_code, 200)
            self.assertContains(get_response, 'data-claim-state="ready"')
            self.assertContains(get_response, 'data-organization-name="Claimable Org"')
            self.assertContains(get_response, 'data-organization-contact-email="contact@claimable.example"')

            post_response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(post_response.json(), {"ok": True, "organization_id": organization.pk})

        organization.refresh_from_db()
        self.assertEqual(organization.representative, "alice")
        self.assertEqual(organization.status, Organization.Status.active)
        self.assertNotEqual(organization.claim_secret, "")
        self.assertNotEqual(organization.claim_secret, old_secret)

        # Their own used link takes the representative to the organization, without claiming again.
        secret = organization.claim_secret
        with patch("core.views_organizations.FreeIPAUser.get", return_value=alice):
            reused_page = self.client.get(reverse("organization-claim", args=[token]))
            reused_response = self.client.post(reverse("api-organization-claim", args=[token]))
        self.assertContains(reused_page, 'data-claim-state="own"')
        self.assertContains(reused_page, 'data-organization-name="Claimable Org"')
        self.assertContains(reused_page, f'data-organization-id="{organization.pk}"')
        self.assertEqual(reused_response.json(), {"ok": True, "organization_id": organization.pk})
        organization.refresh_from_db()
        self.assertEqual(organization.claim_secret, secret)

    def test_claim_api_rejects_invalid_tokens_and_get(self) -> None:
        organization = Organization.objects.create(name="Claimable Org")
        token = make_organization_claim_token(organization)
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with patch("core.views_organizations.FreeIPAUser.get", return_value=alice):
            invalid_response = self.client.post(reverse("api-organization-claim", args=["not-a-valid-token"]))
            get_response = self.client.get(reverse("api-organization-claim", args=[token]))

        self.assertEqual(invalid_response.status_code, 400)
        self.assertEqual(invalid_response.json(), {"ok": False, "state": "invalid"})
        self.assertEqual(get_response.status_code, 405)
        organization.refresh_from_db()
        self.assertEqual(organization.status, Organization.Status.unclaimed)

    def test_claim_links_without_a_matching_organization_or_secret_are_invalid(self) -> None:
        deleted = Organization.objects.create(name="Deleted Org")
        deleted_link = make_organization_claim_token(deleted)
        deleted.delete()
        cases = {
            "organization deleted": deleted_link,
            "no organization id": make_signed_claim_payload({"claim_secret": "secret"}),
        }
        Organization.objects.create(name="Untouched Org")
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        for label, token in cases.items():
            with (
                self.subTest(label),
                patch("core.views_organizations.block_action_without_coc", return_value=None),
                patch_freeipa_users(alice),
            ):
                page = self.client.get(reverse("organization-claim", args=[token]))
                response = self.client.post(reverse("api-organization-claim", args=[token]))

                self.assertContains(page, 'data-claim-state="invalid"')
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"ok": False, "state": "invalid"})
                self.assertFalse(Organization.objects.exclude(representative="").exists())

    def test_claim_that_lost_the_race_does_not_take_the_organization_over(self) -> None:
        organization = Organization.objects.create(name="Contested Org")
        token = make_organization_claim_token(organization)
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser(
            "alice", {"uid": ["alice"], "memberof_group": [], settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: ["US"]},
        )

        def claimed_by_carol_meanwhile(*_args: object, **_kwargs: object) -> None:
            Organization.objects.filter(pk=organization.pk).update(representative="carol")

        with (
            patch("core.views_organizations.block_action_without_coc", side_effect=claimed_by_carol_meanwhile),
            patch_freeipa_users(alice),
        ):
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "state": "invalid"})
        organization.refresh_from_db()
        self.assertEqual(organization.representative, "carol")

    def test_claim_that_freeipa_refuses_leaves_the_organization_and_invitation_unclaimed(self) -> None:
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "category_id": "sponsorship", "enabled": True, "group_cn": "almalinux-gold"},
        )
        organization = Organization.objects.create(name="Refused Org")
        Membership.objects.create(target_organization=organization, membership_type_id="gold", expires_at=FAR_FUTURE)
        invitation = AccountInvitation.objects.create(
            email="invitee@example.org", organization=organization, invited_by_username="staff",
        )
        token = make_organization_claim_token(organization)
        login_as_freeipa(self.client, "alice")

        with fake_freeipa_client() as freeipa, patch("core.views_organizations.block_action_without_coc", return_value=None):
            freeipa.add_user("alice", **{settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: ["US"]})
            freeipa.add_group("almalinux-gold")
            freeipa.failures[("group_add_member", "alice")] = "Insufficient access"
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "Failed to update FreeIPA group membership for the representative."},
        )
        organization.refresh_from_db()
        invitation.refresh_from_db()
        self.assertEqual((organization.representative, organization.status), ("", Organization.Status.unclaimed))
        self.assertIsNone(invitation.accepted_at)

    @override_settings(COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN="code-of-conduct")
    def test_claim_api_refuses_without_signed_coc(self) -> None:
        organization = Organization.objects.create(name="CoC Gate Org")
        token = make_organization_claim_token(organization)
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with (
            patch("core.views_utils.has_signed_coc", return_value=False),
            patch("core.views_organizations.FreeIPAUser.get", return_value=alice),
        ):
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["ok"])
        self.assertIn("before you can claim this organization", response.json()["error"])
        # The API reports the block itself; a queued flash would resurface on the next page load.
        self.assertEqual(list(get_messages(response.wsgi_request)), [])
        organization.refresh_from_db()
        self.assertEqual(organization.status, Organization.Status.unclaimed)

    def test_claim_page_bootstraps_the_claim_api(self) -> None:
        organization = Organization.objects.create(name="Claimable Org")
        token = make_organization_claim_token(organization)
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with (
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
            patch("core.views_organizations.FreeIPAUser.get", return_value=alice),
        ):
            response = self.client.get(reverse("organization-claim", args=[token]))
            post_response = self.client.post(reverse("organization-claim", args=[token]))

        self.assertContains(response, f'data-organization-claim-api-url="{reverse("api-organization-claim", args=[token])}"')
        self.assertNotContains(response, "Claim organization</button>")
        self.assertEqual(post_response.status_code, 405)

    def test_claim_existing_sponsorship_adds_claimant_to_group(self) -> None:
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
            name="Claim Sponsored Org",
            business_contact_email="contact@sponsored.example",
        )
        Membership.objects.create(
            target_organization=organization,
            membership_type_id="gold",
            expires_at=FAR_FUTURE,
        )
        token = make_organization_claim_token(organization)

        login_as_freeipa(self.client, "alice")
        claimant = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with (
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
            patch_freeipa_users(claimant),
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock,
        ):
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 200)
        add_mock.assert_called_once()
        _, add_kwargs = add_mock.call_args
        self.assertEqual(add_kwargs["group_name"], "almalinux-gold")

    def test_claim_invitation_update_failure_rolls_back_freeipa_transition(self) -> None:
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
            name="Claim Rollback Org",
            business_contact_email="contact@rollback.example",
        )
        Membership.objects.create(
            target_organization=organization,
            membership_type_id="gold",
            expires_at=FAR_FUTURE,
        )
        invitation = AccountInvitation.objects.create(
            email="claim-rollover@example.org",
            organization=organization,
            invited_by_username="staff",
        )
        token = make_organization_claim_token(organization)

        login_as_freeipa(self.client, "alice")
        claimant = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})
        original_update = QuerySet.update

        def _failing_update(queryset: QuerySet, **kwargs):
            if queryset.model is AccountInvitation and set(kwargs) == {"accepted_at", "accepted_username"}:
                raise IntegrityError("invitation update failed")
            return original_update(queryset, **kwargs)

        with (
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
            patch_freeipa_users(claimant),
            patch("django.db.models.query.QuerySet.update", autospec=True, side_effect=_failing_update),
            patch.object(FreeIPAUser, "add_to_group", autospec=True) as add_mock,
            patch.object(FreeIPAUser, "remove_from_group", autospec=True) as remove_mock,
        ):
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 409)
        organization.refresh_from_db()
        invitation.refresh_from_db()
        self.assertEqual(organization.representative, "")
        self.assertEqual(organization.status, Organization.Status.unclaimed)
        self.assertIsNone(invitation.accepted_at)
        self.assertEqual(invitation.accepted_username, "")
        add_mock.assert_called_once()
        remove_mock.assert_called_once()
        _, remove_kwargs = remove_mock.call_args
        self.assertEqual(remove_kwargs["group_name"], "almalinux-gold")

    def test_duplicate_representative_claim_handles_clean_error_after_transaction_safe_rollback(self) -> None:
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

        Organization.objects.create(
            name="Existing Rep Org",
            representative="alice",
        )
        organization = Organization.objects.create(
            name="Duplicate Claim Org",
            business_contact_email="contact@duplicate.example",
        )
        Membership.objects.create(
            target_organization=organization,
            membership_type_id="gold",
            expires_at=FAR_FUTURE,
        )
        token = make_organization_claim_token(organization)
        journal = FreeIPARepresentativeSyncJournal(
            old_removed_group_cns=("almalinux-gold",),
            new_added_group_cns=("almalinux-gold",),
        )
        rollback_probe_counts: list[int] = []

        def rollback_probe(
            *, old_representative: str, new_representative: str, journal: FreeIPARepresentativeSyncJournal
        ) -> None:
            self.assertEqual(old_representative, "")
            self.assertEqual(new_representative, "alice")
            self.assertEqual(journal.new_added_group_cns, ("almalinux-gold",))
            rollback_probe_counts.append(Organization.objects.count())

        login_as_freeipa(self.client, "alice")
        claimant = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with (
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
            patch("core.views_organizations.FreeIPAUser.get", return_value=claimant),
            patch(
                "core.organization_representative_transition.sync_organization_representative_groups",
                return_value=journal,
            ),
            patch(
                "core.organization_representative_transition.rollback_organization_representative_groups",
                side_effect=rollback_probe,
            ) as rollback_mock,
        ):
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json(),
            {
                "ok": False,
                "error": (
                    "You already represent an organization and cannot claim another. Contact the Membership "
                    f"Committee ({settings.MEMBERSHIP_COMMITTEE_EMAIL}) if you need to create an additional organization."
                ),
            },
        )
        rollback_mock.assert_called_once()
        self.assertEqual(len(rollback_probe_counts), 1)
        organization.refresh_from_db()
        self.assertEqual(organization.representative, "")
        self.assertEqual(organization.status, Organization.Status.unclaimed)

    def test_a_stranger_cannot_tell_a_used_link_from_a_broken_or_expired_one(self) -> None:
        claimed = Organization.objects.create(name="Secretive Claimed Org", representative="carol")
        # Claimed and cleared since the link was emailed, which rotated the secret.
        cleared = Organization.objects.create(name="Secretive Cleared Org")
        cleared_link = make_organization_claim_token(cleared)
        cleared.claim_secret = "rotated"
        cleared.save()
        unclaimed = Organization.objects.create(name="Secretive Unclaimed Org")
        with patch("django.core.signing.time.time", return_value=0):
            expired_link = make_organization_claim_token(unclaimed)
        links = {
            "broken": "not-a-valid-token",
            "expired": expired_link,
            "used": make_organization_claim_token(claimed),
            "retired": cleared_link,
        }
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        answers: dict[str, tuple[object, ...]] = {}
        with (
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
            patch_freeipa_users(alice),
        ):
            for label, token in links.items():
                page = self.client.get(reverse("organization-claim", args=[token]))
                response = self.client.post(reverse("api-organization-claim", args=[token]))
                body = page.content.decode()
                self.assertNotIn("Secretive", body)
                # The title and the app's own data; the rest of the page holds per-request tokens.
                title = body[body.index("<title>") : body.index("</title>")]
                root = body[body.index("data-organization-claim-root") :].partition("></div>")[0]
                answers[label] = (
                    page.status_code,
                    title,
                    root.replace(token, "TOKEN"),
                    response.status_code,
                    response.content,
                )

        for label in links:
            with self.subTest(label):
                self.assertEqual(answers[label], answers["broken"])
        self.assertIn('data-claim-state="invalid"', str(answers["broken"][2]))

    def test_claim_requires_country_and_redirects_to_profile_when_missing(self) -> None:
        organization = Organization.objects.create(name="Country Gate Org")
        token = make_organization_claim_token(organization)

        login_as_freeipa(self.client, "alice")
        alice_without_country = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})

        with (
            patch("core.views_utils.has_signed_coc", return_value=True),
            patch("core.views_organizations.FreeIPAUser.get", return_value=alice_without_country),
        ):
            response = self.client.get(reverse("organization-claim", args=[token]))

        self.assertEqual(response.status_code, 302)
        expected = f"{reverse('settings')}?tab=profile&highlight=country_code"
        location = str(response["Location"])
        self.assertTrue(location.startswith(expected))
        self.assertIn("return=", location)

    @override_settings(COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN="code-of-conduct")
    def test_claim_requires_signed_coc(self) -> None:
        organization = Organization.objects.create(name="CoC Gate Org")
        token = make_organization_claim_token(organization)

        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": [], "c": ["US"]})

        with (
            patch("core.views_utils.has_signed_coc", return_value=False),
            patch("core.views_organizations.FreeIPAUser.get", return_value=alice),
        ):
            response = self.client.get(reverse("organization-claim", args=[token]))

        self.assertEqual(response.status_code, 302)
        expected = f"{reverse('settings')}?tab=agreements&agreement=code-of-conduct"
        location = str(response["Location"])
        self.assertTrue(location.startswith(expected))
        self.assertIn("return=", location)
