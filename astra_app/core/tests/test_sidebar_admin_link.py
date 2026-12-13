
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa


class SidebarAdminLinkTests(TestCase):
    def test_sidebar_hides_admin_link_for_non_staff(self) -> None:
        login_as_freeipa(self.client, "viewer")

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "displayname": ["Viewer User"],
                "memberof_group": [],
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("elections"))

        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, f'href="{reverse("admin:index")}"')

    def test_sidebar_shows_admin_link_for_staff(self) -> None:
        login_as_freeipa(self.client, "admin")

        admin = FreeIPAUser(
            "admin",
            {
                "uid": ["admin"],
                "displayname": ["Admin User"],
                "memberof_group": ["admins"],
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=admin):
            resp = self.client.get(reverse("elections"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'href="{reverse("admin:index")}"')
