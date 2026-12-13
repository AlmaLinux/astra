from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa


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

    def test_shell_opts_out_of_adminlte_automatic_dark_mode(self) -> None:
        # Without these, AdminLTE's colour-mode module follows the OS dark preference, darkening
        # Bootstrap components while Astra's own light background stays: an unreadable mix.
        response = self.client.get(reverse("privacy-policy"))

        self.assertContains(response, '<html lang="en" data-bs-theme="light" data-lte-color-mode="off">')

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

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=freeipa_user):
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
                "membership_request_detail": "/membership/request/__request_id__/",
                "group_detail": "/group/__group_name__/",
                "election_detail": "/elections/__election_id__/",
                "email_template_content": "/api/v1/email-tools/templates/__template_id__/content",
                "logo": "/static/core/images/almalinux-logo.svg",
            },
        )
        self.assertContains(response, '<script id="site-url-templates" type="application/json">')

    def test_shell_templates_load_base_css(self) -> None:
        public_response = self.client.get(reverse("privacy-policy"))

        self.assertEqual(public_response.status_code, 200)
        self.assertContains(public_response, 'href="/static/core/css/base.css"')