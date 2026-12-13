
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class ProfileBlacklistedEmailAlertTests(TestCase):
    def test_user_profile_detail_blacklisted_email_alert_shown_only_to_self(self) -> None:
        from django_ses.models import BlacklistedEmail

        blacklisted = "bob@example.org"
        BlacklistedEmail.objects.create(email=blacklisted)

        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "sn": ["Builder"],
                "mail": [blacklisted],
            },
        )
        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "givenname": ["View"],
                "sn": ["Er"],
                "mail": ["viewer@example.org"],
            },
        )

        # Self view: should see the alert + link.
        login_as_freeipa(self.client, "bob")
        with (
            patch_freeipa_users(bob, viewer),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "bob"}))

        self.assertEqual(resp.status_code, 200)
        required_actions = {action["id"]: action for action in resp.json()["account_setup"]["required_actions"]}
        self.assertEqual(required_actions["email-blacklisted-alert"], {"id": "email-blacklisted-alert"})

        # Other user view: should not see the alert.
        login_as_freeipa(self.client, "viewer")
        with (
            patch_freeipa_users(bob, viewer),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            resp = self.client.get(reverse("api-user-profile-detail", kwargs={"username": "bob"}))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["account_setup"]["required_actions"], [])
