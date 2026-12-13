from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP
from core.tests.utils_test_data import grant_permission, login_as_freeipa


def _freeipa_user(username: str, **_kwargs: object) -> FreeIPAUser:
    return FreeIPAUser(username, {"uid": [username], "memberof_group": [], "c": ["US"]})


@override_settings(
    DJANGO_VITE={
        "default": {
            "dev_mode": True,
            "dev_server_protocol": "http",
            "dev_server_host": "localhost",
            "dev_server_port": 5173,
            "static_url_prefix": "",
        }
    },
)
class OrganizationFormVueTests(TestCase):
    def setUp(self) -> None:
        freeipa_patcher = patch("core.freeipa.user.FreeIPAUser.get", side_effect=_freeipa_user)
        freeipa_patcher.start()
        self.addCleanup(freeipa_patcher.stop)
        coc_patcher = patch("core.views_utils.has_signed_coc", return_value=True)
        coc_patcher.start()
        self.addCleanup(coc_patcher.stop)

    def test_organization_create_page_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "alice")

        response = self.client.get(reverse("organization-create"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1 class=\"h3 m-0\">Create organization</h1>", html=True)
        self.assertContains(response, 'data-organization-form-mode="create"')
        self.assertContains(response, f'data-organization-form-api-url="{reverse("api-organization-create-detail")}"')
        self.assertContains(response, f'data-organization-form-submit-url="{reverse("api-organization-create")}"')
        self.assertContains(response, f'data-organization-form-cancel-url="{reverse("organizations")}"')
        self.assertContains(
            response,
            'data-organization-form-membership-request-url-template="/organization/__organization_id__/membership/request/"',
        )
        self.assertContains(response, 'data-organization-form-representative-search-url=""')
        self.assertContains(response, f'data-organization-form-privacy-policy-url="{reverse("privacy-policy")}"')
        self.assertContains(response, 'src="http://localhost:5173/src/entrypoints/organizationForm.ts"')
        # The Vue renders the form from the API.
        self.assertNotContains(response, 'name="name"')
        self.assertNotContains(response, "select2.full")

    def test_organization_create_page_loads_the_representative_picker_for_membership_admins(self) -> None:
        grant_permission("reviewer", ASTRA_ADD_MEMBERSHIP)
        login_as_freeipa(self.client, "reviewer")

        response = self.client.get(reverse("organization-create"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'data-organization-form-representative-search-url="{reverse("api-organization-representatives-search")}"',
        )
        self.assertContains(response, "select2.full")
        self.assertContains(response, "select2.css")

    def test_organization_edit_page_renders_vue_shell_contract(self) -> None:
        grant_permission("reviewer", ASTRA_CHANGE_MEMBERSHIP)
        organization = Organization.objects.create(name="Acme Org", representative="alice")
        login_as_freeipa(self.client, "reviewer")

        response = self.client.get(reverse("organization-edit", args=[organization.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1 class=\"h3 m-0\">Edit Acme Org</h1>", html=True)
        self.assertContains(response, 'data-organization-form-mode="edit"')
        self.assertContains(
            response,
            f'data-organization-form-api-url="{reverse("api-organization-edit-detail", args=[organization.pk])}"',
        )
        self.assertContains(
            response,
            f'data-organization-form-submit-url="{reverse("api-organization-edit", args=[organization.pk])}"',
        )
        self.assertContains(
            response,
            f'data-organization-form-cancel-url="{reverse("organization-detail", args=[organization.pk])}"',
        )
        search_url = f"{reverse('api-organization-representatives-search')}?organization_id={organization.pk}"
        self.assertContains(response, f'data-organization-form-representative-search-url="{search_url}"')
        self.assertContains(response, "select2.full")

    def test_form_pages_only_answer_get(self) -> None:
        organization = Organization.objects.create(name="Acme Org", representative="alice")
        login_as_freeipa(self.client, "alice")

        for url in (reverse("organization-create"), reverse("organization-edit", args=[organization.pk])):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, data={"name": "Changed"}).status_code, 405)
        organization.refresh_from_db()
        self.assertEqual(organization.name, "Acme Org")
