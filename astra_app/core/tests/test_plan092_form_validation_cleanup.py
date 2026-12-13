from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant
from core.permissions import ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import grant_permission, login_as_freeipa


class Plan092SendMailValidationIntegrationTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

    def test_send_mail_invalid_post_shows_bootstrap_feedback_without_d_block(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            response = self.client.post(
                reverse("api-send-mail-recipients"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "user@example.com",
                    "reply_to": "not-an-email",
                },
            )

        # The Vue page marks the field invalid from the field errors.
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["errors"],
            {"reply_to": ["Invalid Reply-To address list: ['Enter a valid email address.']"]},
        )
