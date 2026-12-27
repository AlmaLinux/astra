
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class BaseBrandingShellTests(TestCase):
    def test_public_shell_uses_icon_logo_and_account_services_label(self) -> None:
        response = self.client.get(reverse("privacy-policy"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'src="/static/core/images/almalinux-logo.svg"')
        self.assertContains(response, "Account Services")
        self.assertContains(response, "Powered by AlmaLinux Astra")
        self.assertNotContains(response, 'class="brand-image img-circle"')
        self.assertContains(response, 'mask-icon" href="/static/core/images/fav/safari-pinned-tab.svg" color="#082336"')
        self.assertContains(response, "<h1", html=False)

    def _assert_supports_colour_modes(self, response) -> None:
        self.assertContains(response, '<html lang="en">')
        self.assertNotContains(response, 'data-lte-color-mode="off"')
        content = response.content.decode()
        # The pre-paint script must run before any stylesheet to avoid a flash of the wrong mode.
        self.assertLess(content.index("jazzmin/js/colour-mode.js"), content.index("adminlte.min.css"))
        for value in ("light", "dark", "auto"):
            self.assertContains(response, f'data-bs-theme-value="{value}"')
            self.assertContains(response, f'data-lte-theme-icon="{value}"')

    def test_public_shell_supports_colour_modes(self) -> None:
        self._assert_supports_colour_modes(self.client.get(reverse("privacy-policy")))

    def test_authenticated_shell_supports_colour_modes(self) -> None:
        username = "admin"
        login_as_freeipa(self.client, username)
        freeipa_user = FreeIPAUser(
            username,
            {"uid": [username], "givenname": ["A"], "sn": ["Dmin"], "mail": ["admin@example.com"]},
        )

        with patch_freeipa_users(freeipa_user):
            response = self.client.get(f"/user/{username}/")

        self._assert_supports_colour_modes(response)
        self.assertContains(response, "data-global-search-root")
        self.assertContains(response, f'data-global-search-api-url="{reverse("api-search")}"')
        self.assertContains(response, 'data-global-search-directory-access="false"')
        self.assertNotContains(response, 'data-bs-theme="light"')

    def test_authenticated_shell_uses_icon_logo_and_account_services_label(self) -> None:
        username = "admin"
        login_as_freeipa(self.client, username)

        freeipa_user = FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": ["A"],
                "sn": ["Dmin"],
                "mail": ["admin@example.com"],
            },
        )

        with patch_freeipa_users(freeipa_user):
            response = self.client.get(f"/user/{username}/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'src="/static/core/images/almalinux-logo.svg"')
        self.assertContains(response, "Account Services")
        self.assertNotContains(response, 'class="brand-image img-circle"')
        self.assertContains(response, "Powered by AlmaLinux Astra")

    def test_shell_publishes_site_url_templates_for_vue_links(self) -> None:
        # Vue links to these pages from everywhere (shared/urlTemplates.ts), so base.html carries them once.
        response = self.client.get(reverse("privacy-policy"))

        self.assertEqual(
            response.context["site_url_templates"],
            {
                "user_profile": "/user/__username__/",
                "organization_detail": "/organization/__organization_id__/",
                "organization_edit": "/organization/__organization_id__/edit/",
                "organization_invoice": "/organization/__organization_id__/invoice/__invoice_number__/",
                "membership_request_detail": "/membership/request/__request_id__/",
                "group_detail": "/group/__group_name__/",
                "election_detail": "/elections/__election_id__/",
                "election_algorithm": "/elections/algorithm/__version__/",
                "email_template_content": "/api/v1/email-tools/templates/__template_id__/content",
                "login": "/login/",
                "logo": "/static/core/images/almalinux-logo.svg",
            },
        )
        self.assertContains(response, '<script id="site-url-templates" type="application/json">')

    def test_shell_templates_load_base_css(self) -> None:
        public_response = self.client.get(reverse("privacy-policy"))

        self.assertEqual(public_response.status_code, 200)
        self.assertContains(public_response, 'href="/static/core/css/base.css"')