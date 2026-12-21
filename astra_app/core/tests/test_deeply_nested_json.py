from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse

from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users

# json.loads raises RecursionError on this; far below the proxy's body-size cap.
_TOO_DEEP = "[" * 200_000


@override_settings(REGISTRATION_OPEN=True)
class DeeplyNestedJsonTests(TestCase):
    """A hostile body must read as unreadable JSON (a 400 from the endpoint), never as a 500."""

    def _post(self, url: str):
        return self.client.post(url, data=_TOO_DEEP, content_type="application/json")

    def test_anonymous_auth_endpoints_answer_400_json(self) -> None:
        for name in ("api-password-reset-request", "api-register"):
            with self.subTest(name):
                response = self._post(reverse(name))

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response["Content-Type"], "application/json")

    def test_a_signed_in_json_endpoint_answers_400_json(self) -> None:
        login_as_freeipa(self.client, "committee")

        committee = make_freeipa_user(
            "committee", email="committee@example.com", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]
        )
        with patch_freeipa_users(committee):
            response = self.client.post(
                "/api/v1/membership/invitations/bulk", data=_TOO_DEEP, content_type="application/json"
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response["Content-Type"], "application/json")

    def test_ses_webhook_answers_invalid_json(self) -> None:
        with patch("core.views_ses_webhook.allow_request", return_value=True):
            response = self.client.post(reverse("event_webhook"), data=_TOO_DEEP, content_type="application/json")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "Invalid JSON.")
