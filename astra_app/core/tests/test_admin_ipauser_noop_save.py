
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from python_freeipa.exceptions import BadRequest

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class AdminIPAUserNoOpSaveTests(TestCase):
    def test_admin_user_change_noop_does_not_500(self) -> None:
        """Submitting an unchanged admin user form should not 500.

        FreeIPA can respond to `user_mod` with "no modifications to be performed"
        when the request includes values that are already set.
        """

        username = "alex"
        freeipa_user = FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": ["Alex"],
                "sn": ["Admin"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )

        login_as_freeipa(self.client, username)

        def fake_retry(get_client, fn):
            class DummyClient:
                def user_mod(self, _username: str, **_updates: object):
                    raise BadRequest("no modifications to be performed", 400)

            return fn(DummyClient())

        with (
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[SimpleNamespace(cn="admins")]),
            patch_freeipa_users(freeipa_user),
            patch("core.freeipa.user.with_freeipa_service_client_retry", side_effect=fake_retry),
        ):
            url = reverse("admin:core_ipauser_change", args=[username])
            resp = self.client.post(
                url,
                data={
                    "username": username,
                    "first_name": "Alex",
                    "last_name": "Admin",
                    "email": "alex@example.org",
                    "is_active": "on",
                    "groups": ["admins"],
                    "_save": "Save",
                },
                follow=False,
            )

        # A failed save also redirects, but back to the change form with an error.
        self.assertRedirects(resp, reverse("admin:core_ipauser_changelist"), fetch_redirect_response=False)

    def test_admin_user_change_rejects_blank_email_and_names(self) -> None:
        """FreeIPAUser.save() skips blank values, so a blank field must be a form error, not a silent no-op."""
        username = "alex"
        freeipa_user = FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": ["Alex"],
                "sn": ["Admin"],
                "mail": ["alex@example.org"],
                "memberof_group": ["admins"],
            },
        )
        login_as_freeipa(self.client, username)

        with (
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[SimpleNamespace(cn="admins")]),
            patch_freeipa_users(freeipa_user),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[freeipa_user]),
            patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.save") as save,
        ):
            resp = self.client.post(
                reverse("admin:core_ipauser_change", args=[username]),
                data={
                    "username": username,
                    "first_name": "",
                    "last_name": "",
                    "email": "",
                    "is_active": "on",
                    "groups": ["admins"],
                    "_save": "Save",
                },
            )

        self.assertEqual(resp.status_code, 200)
        form = resp.context["adminform"].form
        self.assertEqual(set(form.errors), {"first_name", "last_name", "email"})
        save.assert_not_called()
