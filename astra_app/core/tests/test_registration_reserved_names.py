from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.forms_registration import RegistrationForm
from core.rate_limit import allow_request
from core.tests.utils_test_data import no_such_group, no_such_user


def _form_data(username: str) -> dict[str, str]:
    return {
        "username": username,
        "first_name": "Some",
        "last_name": "One",
        "email": "someone@example.com",
        "over_16": "on",
    }


class ReservedUsernameTests(TestCase):
    def test_the_service_account_prefix_is_reserved(self) -> None:
        form = RegistrationForm(_form_data("bind-keycloak2"))

        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["username"], ["This username is reserved."])

    def test_a_name_that_only_contains_the_prefix_is_not_reserved(self) -> None:
        self.assertNotIn("username", RegistrationForm(_form_data("a-bind-user")).errors)


@override_settings(REGISTRATION_OPEN=True)
class RegistrationGroupNameTests(TestCase):
    def _register(self, client: SimpleNamespace) -> object:
        with (
            patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=client),
            patch("core.views_registration.queue_templated_email", autospec=True),
        ):
            return self.client.post(reverse("api-register"), data=_form_data("admins"))

    def test_a_username_naming_a_freeipa_group_is_refused_before_any_stage_user_exists(self) -> None:
        client = SimpleNamespace(
            user_show=no_such_user,
            group_show=Mock(return_value={"result": {"cn": ["admins"]}}),
            stageuser_add=Mock(),
        )

        response = self._register(client)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["errors"]["username"], ["The username 'admins' is already taken."])
        client.stageuser_add.assert_not_called()

    def test_a_fresh_registration_resets_the_username_s_resend_budget(self) -> None:
        # The stage user a stranger used up the budget of is gone; its successor starts afresh.
        long_scope = "auth.registration_resend_long"
        for _ in range(11):
            allow_request(scope=long_scope, key_parts=["admins"], limit=10, window_seconds=7 * 86400)
        self.assertFalse(allow_request(scope=long_scope, key_parts=["admins"], limit=10, window_seconds=7 * 86400))
        client = SimpleNamespace(
            user_show=no_such_user, group_show=no_such_group, stageuser_add=Mock(return_value={"result": {}})
        )

        self._register(client)

        self.assertTrue(allow_request(scope=long_scope, key_parts=["admins"], limit=10, window_seconds=7 * 86400))

    def test_a_free_username_still_registers(self) -> None:
        client = SimpleNamespace(
            user_show=no_such_user, group_show=no_such_group, stageuser_add=Mock(return_value={"result": {}})
        )

        response = self._register(client)

        self.assertEqual(response.status_code, 200)
        client.stageuser_add.assert_called_once()
