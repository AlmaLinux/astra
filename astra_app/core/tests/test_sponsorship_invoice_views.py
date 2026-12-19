import datetime
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import Membership, MembershipType
from core.permissions import ASTRA_CHANGE_MEMBERSHIP
from core.sponsorship_invoices import InvoiceTerm
from core.tests.test_sponsorship_invoices import SponsorshipInvoiceTestMixin
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users


class SponsorshipInvoiceViewTests(SponsorshipInvoiceTestMixin, TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        grant_permission("committee", ASTRA_CHANGE_MEMBERSHIP)
        self.enterContext(
            patch_freeipa_users(
                *(
                    FreeIPAUser(username, {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": []})
                    for username in ("rep1", "committee", "stranger")
                )
            )
        )

    def _membership_expiring_in(self, days: int, *, membership_type: MembershipType | None = None) -> Membership:
        return self._membership(
            expires_at=timezone.now() + datetime.timedelta(days=days),
            membership_type=membership_type,
        )

    def _api_invoice(self) -> dict[str, object] | None:
        response = self.client.get(reverse("api-organization-detail-page", args=[self.organization.pk]))
        self.assertEqual(response.status_code, 200)
        [membership] = response.json()["organization"]["memberships"]
        return membership["invoice"]

    def _regenerate(self, membership: Membership):
        return self.client.post(
            reverse(
                "api-organization-sponsorship-invoice-regenerate",
                args=[self.organization.pk, membership.membership_type_id],
            )
        )

    def test_representative_sees_invoice_while_renewal_is_pending(self) -> None:
        from core.sponsorship_invoices import invoice_number

        membership = self._membership_expiring_in(30)
        login_as_freeipa(self.client, "rep1")

        self.assertEqual(
            self._api_invoice(),
            {
                "number": invoice_number(membership, InvoiceTerm.renewal),
                "organization_id": self.organization.pk,
                "available": False,
            },
        )

        key = self._invoice_key(membership, InvoiceTerm.renewal)
        default_storage.save(key, ContentFile(b"%PDF-stored"))
        self.assertTrue(self._api_invoice()["available"])

    def _download(self, membership: Membership):
        return self.client.get(self._invoice_path(membership, InvoiceTerm.renewal))

    def test_representative_downloads_the_stored_invoice(self) -> None:
        membership = self._membership_expiring_in(30)
        default_storage.save(self._invoice_key(membership, InvoiceTerm.renewal), ContentFile(b"%PDF-stored"))
        login_as_freeipa(self.client, "rep1")

        response = self._download(membership)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-stored")
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn(self._invoice_filename(membership, InvoiceTerm.renewal), response["Content-Disposition"])

    def test_committee_downloads_the_stored_invoice(self) -> None:
        membership = self._membership_expiring_in(30)
        default_storage.save(self._invoice_key(membership, InvoiceTerm.renewal), ContentFile(b"%PDF-stored"))
        login_as_freeipa(self.client, "committee")

        self.assertEqual(self._download(membership).status_code, 200)

    def test_other_users_and_former_representatives_cannot_download_the_invoice(self) -> None:
        membership = self._membership_expiring_in(30)
        default_storage.save(self._invoice_key(membership, InvoiceTerm.renewal), ContentFile(b"%PDF-stored"))
        self.organization.representative = "someone-else"
        self.organization.save(update_fields=["representative"])

        for username in ("stranger", "rep1"):
            with self.subTest(username=username):
                login_as_freeipa(self.client, username)
                self.assertEqual(self._download(membership).status_code, 404)

    def test_download_of_an_invoice_that_was_never_stored_is_404(self) -> None:
        membership = self._membership_expiring_in(30)
        login_as_freeipa(self.client, "rep1")

        self.assertEqual(self._download(membership).status_code, 404)

    def test_representative_gets_no_invoice_outside_the_renewal_window(self) -> None:
        self._membership_expiring_in(200)
        login_as_freeipa(self.client, "rep1")

        self.assertIsNone(self._api_invoice())

    def test_committee_works_with_the_current_term_invoice_outside_the_renewal_window(self) -> None:
        from core.sponsorship_invoices import invoice_number

        # e.g. a newly approved sponsor whose welcome invoice needs correcting.
        membership = self._membership_expiring_in(200)
        login_as_freeipa(self.client, "committee")

        self.assertEqual(
            self._api_invoice(),
            {
                "number": invoice_number(membership, InvoiceTerm.current),
                "organization_id": self.organization.pk,
                "available": False,
            },
        )

        with patch("core.sponsorship_invoices.render_invoice_pdf", return_value=b"%PDF-current") as render_mock:
            self._regenerate(membership)

        render_mock.assert_called_once_with(membership, InvoiceTerm.current)
        self.assertTrue(default_storage.exists(self._invoice_key(membership, InvoiceTerm.current)))

    def test_free_tiers_have_no_invoice(self) -> None:
        free_tier = MembershipType.objects.create(
            code="community",
            name="Community Sponsor",
            category_id="sponsorship",
            enabled=True,
            annual_dues_usd=0,
        )
        self._membership_expiring_in(30, membership_type=free_tier)
        login_as_freeipa(self.client, "committee")

        self.assertIsNone(self._api_invoice())

    def test_representative_regenerates_invoice_while_renewal_is_pending(self) -> None:

        membership = self._membership_expiring_in(30)
        login_as_freeipa(self.client, "rep1")

        with patch("core.sponsorship_invoices.render_invoice_pdf", return_value=b"%PDF-new") as render_mock:
            response = self._regenerate(membership)

        self.assertEqual(response.json(), {"ok": True})
        render_mock.assert_called_once()
        with default_storage.open(self._invoice_key(membership, InvoiceTerm.renewal), "rb") as stored:
            self.assertEqual(stored.read(), b"%PDF-new")
        [log] = self._invoice_logs()
        self.assertEqual((log["action"], log["actor_username"]), ("invoice_regenerated", "rep1"))

    def test_regenerate_is_refused_for_representative_outside_window_and_strangers(self) -> None:
        membership = self._membership_expiring_in(200)

        for username in ("rep1", "stranger"):
            with self.subTest(username=username):
                login_as_freeipa(self.client, username)
                with patch("core.sponsorship_invoices.render_invoice_pdf") as render_mock:
                    response = self._regenerate(membership)
                self.assertEqual(response.status_code, 404)
                self.assertFalse(response.json()["ok"])
                render_mock.assert_not_called()

    def test_regenerate_requires_post(self) -> None:
        membership = self._membership_expiring_in(30)
        login_as_freeipa(self.client, "rep1")

        with patch("core.sponsorship_invoices.render_invoice_pdf") as render_mock:
            response = self.client.get(
                reverse(
                    "api-organization-sponsorship-invoice-regenerate",
                    args=[self.organization.pk, membership.membership_type_id],
                )
            )

        self.assertEqual(response.status_code, 405)
        render_mock.assert_not_called()

    @override_settings(SPONSORSHIP_INVOICE_REGENERATE_LIMIT=1)
    def test_regenerate_is_rate_limited(self) -> None:
        membership = self._membership_expiring_in(30)
        login_as_freeipa(self.client, "rep1")

        with patch("core.sponsorship_invoices.render_invoice_pdf", return_value=b"%PDF-new") as render_mock:
            self._regenerate(membership)
            response = self._regenerate(membership)

        render_mock.assert_called_once()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "Too many invoice regenerations. Please try again later."},
        )

    def test_regenerate_failure_is_reported_without_crashing(self) -> None:
        membership = self._membership_expiring_in(30)
        login_as_freeipa(self.client, "rep1")

        with (
            patch("core.sponsorship_invoices.render_invoice_pdf", side_effect=RuntimeError("pango exploded")),
            self.assertLogs("core.views_organizations", level="ERROR"),
        ):
            response = self._regenerate(membership)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "The invoice could not be generated. Please try again later."},
        )
        self.assertEqual(self._invoice_logs(), [])

    def test_detail_payload_includes_billing_notes(self) -> None:
        login_as_freeipa(self.client, "rep1")

        response = self.client.get(reverse("api-organization-detail-page", args=[self.organization.pk]))

        self.assertEqual(response.json()["organization"]["billing_notes"], "PO: 70001165892")

    def test_detail_page_bootstraps_regenerate_url_template(self) -> None:
        login_as_freeipa(self.client, "rep1")

        response = self.client.get(reverse("organization-detail", args=[self.organization.pk]))

        template = reverse(
            "api-organization-sponsorship-invoice-regenerate",
            args=[self.organization.pk, "__membership_type_code__"],
        )
        self.assertContains(
            response,
            f'data-organization-detail-sponsorship-invoice-regenerate-url-template="{template}"',
        )

    def test_representative_edits_billing_notes(self) -> None:
        login_as_freeipa(self.client, "rep1")
        org = self.organization
        payload = {
            "name": org.name,
            "country_code": org.country_code,
            "business_contact_name": "Billing Person",
            "business_contact_email": org.business_contact_email,
            "website": "https://example.com",
            "street": org.street,
            "city": org.city,
            "state": org.state,
            "postal_code": org.postal_code,
            "billing_notes": "PO: 123\nAttn: Accounts payable",
        }

        response = self.client.post(reverse("api-organization-edit", args=[org.pk]), data=payload)

        self.assertEqual(response.status_code, 200)
        org.refresh_from_db()
        self.assertEqual(org.billing_notes, "PO: 123\nAttn: Accounts payable")
