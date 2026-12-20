
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import IPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminIPAUserPasswordFieldTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        ContentType.objects.get_for_model(IPAUser)

    def test_admin_user_change_form_hides_password_field(self) -> None:
        username = "alex"
        login_as_freeipa(self.client, username)
        target_user = FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": ["Alex"],
                "sn": ["User"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )

        # Middleware loads session user; admin change view loads edited user.
        with (
            patch_freeipa_users(target_user),
            patch(
                "core.freeipa.group.FreeIPAGroup.all",
                return_value=[SimpleNamespace(cn="admins"), SimpleNamespace(cn="ambassadors")],
            ),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[target_user]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
        ):
            resp = self.client.get(reverse("admin:core_ipauser_change", args=[username]))

        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")
        self.assertNotIn('name="password"', content)

    def test_admin_user_add_form_shows_password_field(self) -> None:
        login_as_freeipa(self.client, "alex")

        admin_user = FreeIPAUser("alex", {"uid": ["alex"], "memberof_group": ["admins"]})

        with (
            patch_freeipa_users(admin_user),
            patch(
                "core.freeipa.group.FreeIPAGroup.all",
                return_value=[SimpleNamespace(cn="admins"), SimpleNamespace(cn="ambassadors")],
            ),
        ):
            resp = self.client.get(reverse("admin:core_ipauser_add"))

        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")
        self.assertIn('name="password"', content)
