import importlib
from io import BytesIO
from unittest.mock import patch
from urllib.parse import quote_plus

from django.conf import settings
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from core.forms_organizations import OrganizationEditForm
from core.forms_selfservice import ProfileForm
from core.freeipa.user import FreeIPAUser
from core.membership import FreeIPARepresentativeSyncError, FreeIPARepresentativeSyncJournal
from core.models import MembershipLog, MembershipRequest, MembershipType, Note, Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import ensure_core_categories, grant_permission, login_as_freeipa

_USER_DISPLAY_NAMES = {"bob": "Bob Example"}


def _png_upload() -> SimpleUploadedFile:
    png = BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(png, format="PNG")
    return SimpleUploadedFile("logo.png", png.getvalue(), content_type="image/png")


def _freeipa_user(username: str, **_kwargs: object) -> FreeIPAUser | None:
    if username == "gone":
        return None
    user_data: dict[str, list[str]] = {"uid": [username], "memberof_group": [], "c": ["US"]}
    if username in _USER_DISPLAY_NAMES:
        user_data["displayname"] = [_USER_DISPLAY_NAMES[username]]
    return FreeIPAUser(username, user_data)


def _valid_payload(*, name: str) -> dict[str, str]:
    return {
        "name": name,
        "country_code": "US",
        "business_contact_name": "Business",
        "business_contact_email": "business@example.com",
        "business_contact_phone": "",
        "pr_marketing_contact_name": "Marketing",
        "pr_marketing_contact_email": "marketing@example.com",
        "pr_marketing_contact_phone": "",
        "technical_contact_name": "Tech",
        "technical_contact_email": "tech@example.com",
        "technical_contact_phone": "",
        "website_logo": "https://example.com/logo-options",
        "website": "https://example.com/",
    }


class OrganizationFormApiTestCase(TestCase):
    def setUp(self) -> None:
        ensure_core_categories()
        freeipa_patcher = patch("core.freeipa.user.FreeIPAUser.get", side_effect=_freeipa_user)
        freeipa_patcher.start()
        self.addCleanup(freeipa_patcher.stop)
        self.coc_patcher = patch("core.views_utils.has_signed_coc", return_value=True)
        self.coc_patcher.start()
        self.addCleanup(self.coc_patcher.stop)

    def _create(self, data: dict[str, object]):
        return self.client.post(reverse("api-organization-create"), data=data)

    def _edit(self, organization: Organization, data: dict[str, object]):
        return self.client.post(reverse("api-organization-edit", args=[organization.pk]), data=data)

    @staticmethod
    def _field(payload: dict[str, object], name: str) -> dict[str, object]:
        fields = payload["form"]["fields"]
        return next(field for field in fields if field["name"] == name)

    @staticmethod
    def _field_names(payload: dict[str, object]) -> list[str]:
        return [field["name"] for field in payload["form"]["fields"]]


class OrganizationCreateApiTests(OrganizationFormApiTestCase):
    def test_create_detail_describes_the_form_without_a_representative_picker(self) -> None:
        login_as_freeipa(self.client, "alice")

        response = self.client.get(reverse("api-organization-create-detail"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        field_names = self._field_names(payload)
        for name in ("name", "street", "city", "state", "postal_code", "country_code", "billing_notes", "logo"):
            self.assertIn(name, field_names)
        self.assertNotIn("representative", field_names)
        self.assertTrue(self._field(payload, "business_contact_email")["required"])
        self.assertFalse(self._field(payload, "technical_contact_email")["required"])
        self.assertEqual(payload["logo_url"], "")

    @override_settings(IMAGE_UPLOAD_MAX_BYTES=3 * 1024 * 1024, IMAGE_UPLOAD_MAX_PIXELS=640 * 640)
    def test_create_detail_says_which_logo_files_the_upload_takes(self) -> None:
        login_as_freeipa(self.client, "alice")

        payload = self.client.get(reverse("api-organization-create-detail")).json()

        self.assertEqual(payload["logo_max_bytes"], 3 * 1024 * 1024)
        self.assertEqual(payload["logo_max_pixels"], 640 * 640)
        self.assertEqual(payload["logo_formats"], ["PNG", "JPEG", "GIF", "WEBP"])

    def test_create_detail_offers_the_representative_picker_to_membership_admins(self) -> None:
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        response = self.client.get(reverse("api-organization-create-detail"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._field(response.json(), "representative")["value"], "")

    def test_create_makes_the_creator_the_representative(self) -> None:
        login_as_freeipa(self.client, "alice")
        payload = _valid_payload(name="AliceCo")
        payload["representative"] = "bob"
        payload["country_code"] = "ca"

        response = self._create(payload)

        created = Organization.objects.get(name="AliceCo")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "id": created.pk, "is_representative": True})
        self.assertEqual(created.representative, "alice")
        self.assertEqual(created.country_code, "CA")

    def test_membership_admin_creates_an_organization_for_another_representative(self) -> None:
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        # Being a representative already doesn't stop a committee member creating one for someone else.
        Organization.objects.create(name="Reviewer Org", representative="reviewer")
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="ReviewCo")
        payload["representative"] = "bob"

        response = self._create(payload)

        created = Organization.objects.get(name="ReviewCo")
        self.assertEqual(response.json(), {"ok": True, "id": created.pk, "is_representative": False})
        self.assertEqual(created.representative, "bob")

    @override_settings(MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_LIMIT=2, MEMBERSHIP_REQUEST_SUBMIT_RATE_LIMIT_WINDOW_SECONDS=600)
    def test_create_and_delete_loops_are_rate_limited_per_user(self) -> None:
        login_as_freeipa(self.client, "alice")

        first = self._create(_valid_payload(name="Org 1"))
        deleted = self.client.post(reverse("api-organization-delete", args=[first.json()["id"]]))
        second = self._create(_valid_payload(name="Org 2"))

        self.assertEqual((first.status_code, deleted.status_code, second.status_code), (200, 200, 429))
        self.assertFalse(Organization.objects.filter(name="Org 2").exists())

        # The same budget covers deleting and logo uploads, but not an edit without a logo.
        kept = Organization.objects.create(
            name="Kept Org", representative="alice", country_code="US", website="https://example.com/",
        )
        refused_delete = self.client.post(reverse("api-organization-delete", args=[kept.pk]))
        refused_logo = self._edit(kept, {**_valid_payload(name="Kept Org"), "logo": _png_upload()})
        plain_edit = self._edit(kept, _valid_payload(name="Kept Org Renamed"))

        self.assertEqual(
            (refused_delete.status_code, refused_logo.status_code, plain_edit.status_code), (429, 429, 200),
        )
        kept.refresh_from_db()
        self.assertEqual(kept.name, "Kept Org Renamed")
        self.assertFalse(kept.logo)

    def test_a_storage_error_while_saving_the_logo_leaves_no_organization(self) -> None:
        login_as_freeipa(self.client, "alice")
        self.client.raise_request_exception = False

        with patch("django.core.files.storage.memory.InMemoryStorage._save", side_effect=OSError("bucket down")):
            response = self.client.post(
                reverse("api-organization-create"), data={**_valid_payload(name="Logo Org"), "logo": _png_upload()}
            )

        self.assertEqual(response.status_code, 500)
        self.assertFalse(Organization.objects.filter(name="Logo Org").exists())

    def test_membership_admin_who_represents_an_organization_must_pick_a_representative(self) -> None:
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        Organization.objects.create(name="Reviewer Org", representative="reviewer")
        login_as_freeipa(self.client, "reviewer")

        response = self._create(_valid_payload(name="No Rep Org"))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"],
            {"representative": ["You already represent an organization. Select a different representative."]},
        )
        self.assertFalse(Organization.objects.filter(name="No Rep Org").exists())

    def test_create_rejects_a_representative_of_another_organization(self) -> None:
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        Organization.objects.create(name="Bob Org", representative="bob")
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="Second Bob Org")
        payload["representative"] = "bob"

        response = self._create(payload)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"]["representative"],
            ["That user is already the representative of another organization."],
        )

    def test_create_that_loses_the_race_for_a_representative_is_a_form_error(self) -> None:
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        original_save = OrganizationEditForm.save
        cases = {
            "creator": ("alice", "", "__all__", "You already represent an organization and cannot create another."),
            "picked by the committee": (
                "reviewer", "carol", "representative", "That user is already the representative of another organization.",
            ),
        }
        for label, (username, picked, field, message) in cases.items():
            representative = picked or username

            def save_after_competing_create(
                form: OrganizationEditForm, *args: object, taken: str = representative, **kwargs: object,
            ) -> Organization:
                Organization.objects.create(name=f"Competing {taken}", representative=taken)
                return original_save(form, *args, **kwargs)

            with self.subTest(label), patch.object(OrganizationEditForm, "save", save_after_competing_create):
                login_as_freeipa(self.client, username)
                response = self._create(_valid_payload(name="Late Org") | {"representative": picked})

                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()["errors"][field][0].startswith(message), response.json())
                self.assertFalse(Organization.objects.filter(name="Late Org").exists())

    def test_create_validation_errors_come_back_by_field(self) -> None:
        login_as_freeipa(self.client, "alice")
        cases = {
            "missing country": ({"country_code": ""}, {"country_code": ["This field is required."]}),
            "unknown country": ({"country_code": "ZZ"}, {"country_code": ["Choose a country from the list."]}),
            "numeric country": ({"country_code": "1A"}, {"country_code": ["Choose a country from the list."]}),
            "missing name and website": (
                {"name": "", "website": ""},
                {"name": ["This field is required."], "website": ["This field is required."]},
            ),
        }
        for label, (overrides, expected_errors) in cases.items():
            with self.subTest(label):
                payload = _valid_payload(name="Invalid Org") | overrides
                response = self._create(payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"ok": False, "errors": expected_errors})
        self.assertFalse(Organization.objects.filter(name="Invalid Org").exists())

    def test_create_reports_errors_on_every_contact_tab(self) -> None:
        login_as_freeipa(self.client, "bob")
        payload = {
            "name": "AlmaLinux",
            "website": "https://almalinux.org/",
            "country_code": "US",
            "pr_marketing_contact_email": "not-an-email",
            "technical_contact_email": "not-an-email",
        }

        response = self._create(payload)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            set(response.json()["errors"]),
            {"business_contact_name", "business_contact_email", "pr_marketing_contact_email", "technical_contact_email"},
        )

    def test_create_requires_a_signed_code_of_conduct(self) -> None:
        self.coc_patcher.stop()
        login_as_freeipa(self.client, "alice")

        with patch("core.views_utils.has_signed_coc", return_value=False):
            page = self.client.get(reverse("organization-create"))
            detail = self.client.get(reverse("api-organization-create-detail"))
            response = self._create(_valid_payload(name="Blocked Org"))
        self.coc_patcher.start()

        expected_fix_url = (
            f"{reverse('settings')}?tab=agreements&agreement={quote_plus(settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN)}"
        )
        self.assertEqual(page.status_code, 302)
        self.assertTrue(page["Location"].startswith(expected_fix_url))
        self.assertIn("return=", page["Location"])
        reason = f"You must sign the {settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN} before you can create an organization."
        for api_response in (detail, response):
            self.assertEqual(api_response.status_code, 403)
            self.assertEqual(api_response.json(), {"ok": False, "error": reason})
        self.assertFalse(Organization.objects.filter(name="Blocked Org").exists())

    def test_representative_cannot_create_a_second_organization(self) -> None:
        Organization.objects.create(name="Existing Org", representative="bob")
        login_as_freeipa(self.client, "bob")

        page = self.client.get(reverse("organization-create"))
        detail = self.client.get(reverse("api-organization-create-detail"))
        response = self._create(_valid_payload(name="Second Org"))

        self.assertEqual(page.status_code, 302)
        self.assertEqual(page["Location"], reverse("organizations"))
        for api_response in (detail, response):
            self.assertEqual(api_response.status_code, 403)
            self.assertIn("You already represent an organization and cannot create another.", api_response.json()["error"])
            self.assertIn(settings.MEMBERSHIP_COMMITTEE_EMAIL, api_response.json()["error"])
        self.assertFalse(Organization.objects.filter(name="Second Org").exists())

    def test_create_endpoint_only_accepts_post(self) -> None:
        login_as_freeipa(self.client, "alice")

        response = self.client.get(reverse("api-organization-create"))

        self.assertEqual(response.status_code, 405)
        self.assertFalse(response.json()["ok"])


class OrganizationEditApiTests(OrganizationFormApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.organization = Organization.objects.create(
            name="AlmaLinux",
            business_contact_name="Business Person",
            business_contact_email="contact@almalinux.org",
            website_logo="https://example.com/logo-options",
            website="https://almalinux.org/",
            country_code="US",
            representative="bob",
        )

    def test_representative_gets_the_current_values_without_a_representative_picker(self) -> None:
        login_as_freeipa(self.client, "bob")

        response = self.client.get(reverse("api-organization-edit-detail", args=[self.organization.pk]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(self._field(payload, "name")["value"], "AlmaLinux")
        self.assertEqual(self._field(payload, "business_contact_email")["value"], "contact@almalinux.org")
        self.assertNotIn("representative", self._field_names(payload))
        # Membership requests are handled on their own page.
        self.assertNotIn("membership_type", self._field_names(payload))
        self.assertEqual(payload["representative_full_name"], "")

    def test_membership_admin_gets_the_current_representative(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        response = self.client.get(reverse("api-organization-edit-detail", args=[self.organization.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._field(response.json(), "representative")["value"], "bob")
        self.assertEqual(response.json()["representative_full_name"], "Bob Example")

    def test_representative_updates_the_organization(self) -> None:
        login_as_freeipa(self.client, "bob")
        payload = _valid_payload(name="AlmaLinux Updated")
        payload["business_contact_email"] = "hello@almalinux.org"
        payload["billing_notes"] = "PO: 123\nAttn: Accounts payable"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "id": self.organization.pk})
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.name, "AlmaLinux Updated")
        self.assertEqual(self.organization.business_contact_email, "hello@almalinux.org")
        self.assertEqual(self.organization.billing_notes, "PO: 123\nAttn: Accounts payable")
        self.assertEqual(self.organization.representative, "bob")

    def test_committee_edit_without_a_representative_key_keeps_the_representative(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        with patch("core.organization_representative_transition.sync_organization_representative_groups") as sync_mock:
            response = self._edit(self.organization, _valid_payload(name="Renamed"))

        self.assertEqual(response.status_code, 200)
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.name, "Renamed")
        self.assertEqual(self.organization.representative, "bob")
        sync_mock.assert_not_called()

    def test_changing_the_representative_retires_an_old_claim_link(self) -> None:
        from core.organization_claim import make_organization_claim_token

        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        unclaimed = Organization.objects.create(name="Unclaimed Org", business_contact_email="c@example.com")
        token = make_organization_claim_token(unclaimed)
        login_as_freeipa(self.client, "reviewer")
        for representative in ("carol", ""):
            response = self._edit(unclaimed, {**_valid_payload(name="Unclaimed Org"), "representative": representative})
            self.assertEqual(response.status_code, 200)
        unclaimed.refresh_from_db()
        self.assertEqual(unclaimed.status, Organization.Status.unclaimed)

        login_as_freeipa(self.client, "alice")
        with patch("core.views_organizations.block_action_without_country_code", return_value=None):
            response = self.client.post(reverse("api-organization-claim", args=[token]))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "state": "invalid"})

    def _edit_while_organization_changes(
        self, username: str, *, posted: dict[str, str] | None = None, **concurrent_changes: str
    ):
        """Post an edit (plus *posted*), applying *concurrent_changes* to the row between the view's load and its save."""
        real_is_valid = OrganizationEditForm.is_valid

        def is_valid_after_concurrent_write(form: OrganizationEditForm) -> bool:
            Organization.objects.filter(pk=self.organization.pk).update(**concurrent_changes)
            return real_is_valid(form)

        login_as_freeipa(self.client, username)
        with patch.object(OrganizationEditForm, "is_valid", autospec=True, side_effect=is_valid_after_concurrent_write):
            return self._edit(self.organization, {**_valid_payload(name="Edited Name"), **(posted or {})})

    def test_deleting_the_organization_deletes_its_logo(self) -> None:
        login_as_freeipa(self.client, "bob")
        self.assertEqual(self._edit(self.organization, {**_valid_payload(name="AlmaLinux"), "logo": _png_upload()}).status_code, 200)
        self.organization.refresh_from_db()
        logo_name = self.organization.logo.name
        self.assertTrue(default_storage.exists(logo_name))

        response = self.client.post(reverse("api-organization-delete", args=[self.organization.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(default_storage.exists(logo_name))

    def test_a_logo_that_cannot_be_deleted_does_not_fail_the_organization_deletion(self) -> None:
        login_as_freeipa(self.client, "bob")
        self.assertEqual(self._edit(self.organization, {**_valid_payload(name="AlmaLinux"), "logo": _png_upload()}).status_code, 200)

        with patch(
            "django.core.files.storage.memory.InMemoryStorage.delete", side_effect=OSError("bucket down"),
        ) as delete:
            response = self.client.post(reverse("api-organization-delete", args=[self.organization.pk]))

        delete.assert_called_once()
        self.assertEqual(response.json(), {"ok": True})
        self.assertFalse(Organization.objects.filter(pk=self.organization.pk).exists())

    def test_a_representative_freeipa_no_longer_has_still_shows(self) -> None:
        Organization.objects.filter(pk=self.organization.pk).update(representative="gone")
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        detail = self.client.get(reverse("api-organization-detail-page", args=[self.organization.pk]))
        form = self.client.get(reverse("api-organization-edit-detail", args=[self.organization.pk]))

        self.assertEqual(detail.json()["organization"]["representative"], {"username": "gone", "full_name": "gone"})
        self.assertEqual(self._field(form.json(), "representative")["value"], "gone")
        self.assertEqual(form.json()["representative_full_name"], "")

    def test_edit_that_loses_the_race_for_a_representative_is_a_form_error(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        original_save = Organization.save

        def save_after_competing_create(organization: Organization, *args: object, **kwargs: object) -> None:
            if organization.pk == self.organization.pk:
                Organization.objects.create(name="Competing Org", representative="carol")
            original_save(organization, *args, **kwargs)

        with patch.object(Organization, "save", save_after_competing_create):
            response = self._edit(self.organization, {**_valid_payload(name="AlmaLinux"), "representative": "carol"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"]["representative"],
            ["That user is already the representative of another organization."],
        )
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.representative, "bob")

    def test_committee_edit_that_left_the_representative_alone_keeps_a_concurrent_change(self) -> None:
        # The page was rendered with bob; the invitee claimed the organization before the save.
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)

        with patch("core.organization_representative_transition.sync_organization_representative_groups") as sync_mock:
            response = self._edit_while_organization_changes(
                "reviewer",
                posted={"representative": "bob", "initial-representative": "bob"},
                representative="carol",
            )

        self.assertEqual(response.status_code, 200)
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.name, "Edited Name")
        self.assertEqual(self.organization.representative, "carol")
        sync_mock.assert_not_called()

    def test_committee_edit_that_picked_another_representative_applies_it(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)

        with patch("core.organization_representative_transition.sync_organization_representative_groups"):
            response = self._edit_while_organization_changes(
                "reviewer", posted={"representative": "dave", "initial-representative": "bob"}
            )

        self.assertEqual(response.status_code, 200)
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.representative, "dave")

    def test_edit_without_representative_field_keeps_a_concurrent_claim(self) -> None:
        self.organization.representative = ""
        self.organization.claim_secret = "old-secret"
        self.organization.save()
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)

        response = self._edit_while_organization_changes("reviewer", representative="carol", claim_secret="rotated")

        self.assertEqual(response.status_code, 200)
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.name, "Edited Name")
        self.assertEqual(self.organization.representative, "carol")
        self.assertEqual(self.organization.claim_secret, "rotated")

    def test_edit_by_a_representative_who_was_just_replaced_changes_nothing(self) -> None:
        response = self._edit_while_organization_changes("bob", representative="carol")

        self.assertEqual(response.status_code, 404)
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.name, "AlmaLinux")
        self.assertEqual(self.organization.representative, "carol")

    def test_country_change_is_normalized_and_signalled(self) -> None:
        login_as_freeipa(self.client, "bob")
        payload = _valid_payload(name="AlmaLinux")
        payload["country_code"] = "de"
        signal_module = importlib.import_module("core.signals")

        with (
            patch.object(signal_module.organization_country_changed, "send", autospec=True) as send_mock,
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 200)
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.country_code, "DE")
        send_mock.assert_called_once()
        kwargs = send_mock.call_args.kwargs
        self.assertEqual(kwargs["sender"], Organization)
        self.assertEqual((kwargs["old_country"], kwargs["new_country"], kwargs["actor"]), ("US", "DE", "bob"))
        self.assertEqual(kwargs["organization"].country_code, "DE")

    def _country_field(self, url_name: str, *args: int) -> dict[str, object]:
        response = self.client.get(reverse(url_name, args=args))
        self.assertEqual(response.status_code, 200)
        return self._field(response.json(), "country_code")

    def _store_country(self, code: str) -> None:
        Organization.objects.filter(pk=self.organization.pk).update(country_code=code)

    def test_form_offers_the_same_countries_as_settings(self) -> None:
        login_as_freeipa(self.client, "bob")
        expected = [{"value": value, "label": label} for value, label in ProfileForm().fields["country_code"].choices]

        for url_name, args in (
            ("api-organization-edit-detail", [self.organization.pk]),
            ("api-organization-create-detail", []),
        ):
            with self.subTest(url_name):
                if not args:
                    Organization.objects.filter(pk=self.organization.pk).delete()
                field = self._country_field(url_name, *args)
                self.assertEqual(field["widget"], "select")
                self.assertEqual(field["options"], expected)
                self.assertIn({"value": "US", "label": "United States - US"}, field["options"])

    def test_edit_detail_offers_a_stored_country_that_is_not_in_the_list(self) -> None:
        self._store_country("XK")
        login_as_freeipa(self.client, "bob")

        field = self._country_field("api-organization-edit-detail", self.organization.pk)

        self.assertEqual(field["value"], "XK")
        self.assertEqual(field["options"][-1], {"value": "XK", "label": "XK"})

    def test_editing_another_field_keeps_a_stored_country_that_is_not_in_the_list(self) -> None:
        self._store_country("XK")
        login_as_freeipa(self.client, "bob")
        payload = _valid_payload(name="AlmaLinux")
        payload["country_code"] = "XK"
        payload["city"] = "Prishtina"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 200, response.content)
        self.organization.refresh_from_db()
        self.assertEqual((self.organization.city, self.organization.country_code), ("Prishtina", "XK"))

    def test_edit_refuses_a_new_unknown_country_even_when_the_stored_one_is_unlisted(self) -> None:
        self._store_country("XK")
        login_as_freeipa(self.client, "bob")
        payload = _valid_payload(name="AlmaLinux")
        payload["country_code"] = "ZZ"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"], {"country_code": ["Choose a country from the list."]})
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.country_code, "XK")

    def test_edit_reports_errors_on_every_contact_tab(self) -> None:
        login_as_freeipa(self.client, "bob")
        payload = {
            "name": "AlmaLinux",
            "website": "https://almalinux.org/",
            "country_code": "US",
            "pr_marketing_contact_email": "not-an-email",
            "technical_contact_email": "not-an-email",
        }

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            set(response.json()["errors"]),
            {"business_contact_name", "business_contact_email", "pr_marketing_contact_email", "technical_contact_email"},
        )

    def test_logo_keys_cannot_be_enumerated_from_organization_ids(self) -> None:
        from core.models import organization_logo_upload_to

        other = Organization.objects.create(name="Next Org")
        keys = {organization_logo_upload_to(org, "logo.png") for org in (self.organization, other)}

        self.assertEqual(len(keys), 2)
        for org in (self.organization, other):
            self.assertNotIn(f"organizations/logos/{org.pk}.png", keys)
        # Same organization, same key: replacing a logo overwrites it instead of leaving a stale object.
        self.assertEqual(
            organization_logo_upload_to(self.organization, "a.png"),
            organization_logo_upload_to(self.organization, "b.png"),
        )

    def test_logo_upload_is_stored_as_png_under_a_key_not_derived_from_the_id(self) -> None:
        from PIL import Image

        login_as_freeipa(self.client, "bob")
        jpeg = BytesIO()
        Image.new("RGB", (2, 2), color=(200, 10, 10)).save(jpeg, format="JPEG")
        payload: dict[str, object] = _valid_payload(name="AlmaLinux")
        payload["logo"] = SimpleUploadedFile("logo.jpg", jpeg.getvalue(), content_type="image/jpeg")

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 200)
        self.organization.refresh_from_db()
        self.assertNotEqual(self.organization.logo.name, f"organizations/logos/{self.organization.pk}.png")
        expected_logo_path = self.organization.logo.name
        self.assertTrue(expected_logo_path.startswith("organizations/logos/"))
        self.organization.logo.open("rb")
        try:
            self.assertEqual(self.organization.logo.read(8), b"\x89PNG\r\n\x1a\n")
        finally:
            self.organization.logo.close()

        detail = self.client.get(reverse("api-organization-edit-detail", args=[self.organization.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.json()["logo_url"].endswith(expected_logo_path))
        # Browsers can't prefill a file input, so the stored logo is reported only through logo_url.
        self.assertEqual(self._field(detail.json(), "logo")["value"], "")
        detail_page = self.client.get(reverse("api-organization-detail-page", args=[self.organization.pk]))
        self.assertTrue(detail_page.json()["organization"]["logo_url"].endswith(expected_logo_path))

    def _png_with_corrupt_pixel_data(self) -> bytes:
        """A PNG whose chunk CRCs are valid but whose IDAT is not a zlib stream, so only a full decode fails."""
        import struct
        import zlib

        def chunk(kind: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        header = struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", b"garbage") + chunk(b"IEND", b"")

    def _bad_logos(self) -> dict[str, SimpleUploadedFile]:
        from PIL import Image

        # Mode "1" keeps the file tiny while the header declares more pixels than the budget.
        bomb = BytesIO()
        Image.new("1", (10_000, 10_000)).save(bomb, format="PNG")
        bmp = BytesIO()
        Image.new("RGB", (8, 8)).save(bmp, format="BMP")
        return {
            "bomb": SimpleUploadedFile("logo.png", bomb.getvalue()),
            "corrupt": SimpleUploadedFile("logo.png", self._png_with_corrupt_pixel_data()),
            "bmp": SimpleUploadedFile("logo.bmp", bmp.getvalue()),
        }

    def test_create_with_an_unusable_logo_is_a_form_error_and_creates_nothing(self) -> None:
        login_as_freeipa(self.client, "carol")
        for name, logo in self._bad_logos().items():
            with self.subTest(name):
                payload: dict[str, object] = _valid_payload(name=f"Logo {name}")
                payload["logo"] = logo

                response = self._create(payload)

                self.assertEqual(response.status_code, 400)
                self.assertIn("logo", response.json()["errors"])
                self.assertFalse(Organization.objects.filter(name=f"Logo {name}").exists())
                self.assertFalse(Organization.objects.filter(representative="carol").exists())

    def test_edit_with_an_unusable_logo_keeps_the_stored_logo(self) -> None:
        login_as_freeipa(self.client, "bob")
        for name, logo in self._bad_logos().items():
            with self.subTest(name):
                payload: dict[str, object] = _valid_payload(name="AlmaLinux")
                payload["logo"] = logo

                response = self._edit(self.organization, payload)

                self.assertEqual(response.status_code, 400)
                self.assertIn("logo", response.json()["errors"])
                self.organization.refresh_from_db()
                self.assertFalse(self.organization.logo)

    def test_users_who_cannot_edit_get_not_found(self) -> None:
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        cases = {"viewer": "reviewer", "other user": "alice"}
        for label, username in cases.items():
            with self.subTest(label):
                login_as_freeipa(self.client, username)
                page = self.client.get(reverse("organization-edit", args=[self.organization.pk]))
                detail = self.client.get(reverse("api-organization-edit-detail", args=[self.organization.pk]))
                response = self._edit(self.organization, _valid_payload(name="Hijacked"))
                self.assertEqual(page.status_code, 404)
                self.assertEqual(detail.status_code, 404)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {"ok": False, "error": "Not found."})
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.name, "AlmaLinux")

    def test_edit_endpoint_only_accepts_post(self) -> None:
        login_as_freeipa(self.client, "bob")

        response = self.client.get(reverse("api-organization-edit", args=[self.organization.pk]))

        self.assertEqual(response.status_code, 405)

    def test_membership_admin_changes_the_representative(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="AlmaLinux")
        payload["representative"] = "carol"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 200)
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.representative, "carol")

    def test_membership_admin_can_leave_an_unclaimed_organization_without_representative(self) -> None:
        organization = Organization.objects.create(
            name="Unclaimed Editable",
            business_contact_name="Business",
            business_contact_email="business@example.com",
            website="https://example.com/",
            representative="",
        )
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="Unclaimed Editable Updated")
        payload["representative"] = ""

        response = self._edit(organization, payload)

        self.assertEqual(response.status_code, 200)
        organization.refresh_from_db()
        self.assertEqual(organization.name, "Unclaimed Editable Updated")
        self.assertEqual(organization.representative, "")
        self.assertEqual(organization.status, Organization.Status.unclaimed)

    def test_representative_cannot_be_a_representative_of_another_organization(self) -> None:
        Organization.objects.create(name="Carol Org", representative="carol")
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="AlmaLinux")
        payload["representative"] = "carol"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"]["representative"],
            ["That user is already the representative of another organization."],
        )
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.representative, "bob")

    def test_representative_must_be_an_existing_user(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        response = self._edit(self.organization, {**_valid_payload(name="AlmaLinux"), "representative": "gone"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"]["representative"], ["Unknown user: gone"])
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.representative, "bob")

    def test_representative_username_is_stored_in_freeipa_case(self) -> None:
        # FreeIPA usernames are lowercase; a mixed-case entry would never match the
        # representative's own session username.
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="AlmaLinux")
        payload["representative"] = "Carol"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 200)
        self.organization.refresh_from_db()
        self.assertEqual(self.organization.representative, "carol")

    def test_representative_uniqueness_ignores_case(self) -> None:
        Organization.objects.create(name="Carol Org", representative="carol")
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="AlmaLinux")
        payload["representative"] = "CAROL"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"]["representative"],
            ["That user is already the representative of another organization."],
        )

    def test_representative_group_sync_failure_is_reported(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="AlmaLinux Renamed")
        payload["representative"] = "carol"

        with patch(
            "core.views_organizations.apply_organization_representative_transition",
            side_effect=FreeIPARepresentativeSyncError(
                journal=FreeIPARepresentativeSyncJournal(old_removed_group_cns=(), new_added_group_cns=()),
                failure_details={"almalinux-gold": "boom"},
            ),
        ):
            response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 502)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "Failed to update FreeIPA group membership for the representative."},
        )
        self.organization.refresh_from_db()
        self.assertEqual((self.organization.name, self.organization.representative), ("AlmaLinux", "bob"))

    def test_representative_change_logs_pending_requests_and_notes(self) -> None:
        membership_type, _ = MembershipType.objects.update_or_create(
            code="silver",
            defaults={"name": "Silver Sponsor Member", "category_id": "sponsorship", "sort_order": 1, "enabled": True},
        )
        membership_request = MembershipRequest.objects.create(
            requested_username="",
            requested_organization=self.organization,
            membership_type=membership_type,
            status=MembershipRequest.Status.pending,
        )
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        grant_permission("reviewer", ASTRA_VIEW_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="AlmaLinux")
        payload["representative"] = "carol"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 200)
        log = MembershipLog.objects.get(
            membership_request=membership_request,
            target_organization=self.organization,
            action=MembershipLog.Action.representative_changed,
        )
        self.assertEqual(log.actor_username, "reviewer")
        self.assertEqual(log.target_username, "")
        self.assertEqual(log.membership_type_id, membership_type.pk)
        self.assertEqual((log.old_representative, log.new_representative), ("bob", "carol"))
        note = Note.objects.get(membership_request=membership_request)
        self.assertEqual(note.username, "reviewer")
        self.assertEqual(note.action, {"type": "representative_changed", "old": "bob", "new": "carol"})

        notes_response = self.client.get(reverse("api-membership-request-notes", args=[membership_request.pk]))
        entry = notes_response.json()["groups"][0]["entries"][0]
        self.assertEqual(entry["action"], {"type": "representative_changed", "old": "bob", "new": "carol"})

    def test_representative_change_without_pending_requests_logs_nothing(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")
        payload = _valid_payload(name="AlmaLinux")
        payload["representative"] = "carol"

        response = self._edit(self.organization, payload)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(MembershipLog.objects.filter(action=MembershipLog.Action.representative_changed).exists())
        self.assertEqual(Note.objects.count(), 0)
