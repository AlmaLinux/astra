"""A mistyped confirmation is an error of the confirmation field, on every form that sets a password."""

from types import SimpleNamespace
from typing import override
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.http import HttpResponse
from django.test import TestCase
from django.urls import reverse

from core.forms_auth import ExpiredPasswordChangeForm, PasswordResetSetForm
from core.forms_base import StyledForm
from core.forms_registration import PasswordSetForm
from core.forms_selfservice import PasswordChangeFreeIPAForm
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users
from core.tokens import make_password_reset_token, make_registration_activation_token

MISMATCH = "This does not match the new password."

# Each form with its password field, its confirmation field and the other fields it requires.
FORMS: tuple[tuple[type[StyledForm], str, str, dict[str, str]], ...] = (
    (PasswordChangeFreeIPAForm, "new_password", "confirm_new_password", {"current_password": "old"}),
    (ExpiredPasswordChangeForm, "new_password", "confirm_new_password", {"username": "alice", "current_password": "old"}),
    (PasswordResetSetForm, "password", "password_confirm", {}),
    (PasswordSetForm, "password", "password_confirm", {}),
)


class PasswordConfirmationTests(TestCase):
    @override
    def setUp(self) -> None:
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))

    def test_a_mismatch_is_reported_on_the_confirmation_field_only(self) -> None:
        for form_class, password, confirm, others in FORMS:
            with self.subTest(form=form_class.__name__):
                form = form_class({**others, password: "S3curePassword!", confirm: "S3curePassword?"})

                self.assertFalse(form.is_valid())
                self.assertEqual(form.errors, {confirm: [MISMATCH]})

    def test_a_mismatch_does_not_hide_that_the_password_is_refused(self) -> None:
        for form_class, password, confirm, others in FORMS:
            with self.subTest(form=form_class.__name__):
                form = form_class({**others, password: "12345678", confirm: "87654321"})

                self.assertFalse(form.is_valid())
                self.assertIn(password, form.errors)
                self.assertEqual(form.errors[confirm], [MISMATCH])


class PasswordConfirmationApiTests(TestCase):
    """What each page receives for a mismatch, and that FreeIPA is not asked to change anything."""

    @override
    def setUp(self) -> None:
        cache.clear()
        self.min_length = self.enterContext(
            patch("core.forms_security.password_min_length", autospec=True, return_value=None)
        )

    def _assert_refused_on(self, response: HttpResponse, confirm: str) -> None:
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["errors"], {confirm: [MISMATCH]})

    def test_settings(self) -> None:
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(make_freeipa_user("alice", email="alice@example.test")),
            patch("core.views_settings.password.build_freeipa_client", autospec=True) as ipa_client,
        ):
            response = self.client.post(
                reverse("api-settings-password"),
                {"current_password": "old", "new_password": "S3curePassword!", "confirm_new_password": "other"},
            )

        self._assert_refused_on(response, "confirm_new_password")
        ipa_client.assert_not_called()

    def test_settings_shows_the_minimum_length_it_enforces(self) -> None:
        login_as_freeipa(self.client, "alice")
        self.min_length.return_value = 12

        with (
            patch_freeipa_users(make_freeipa_user("alice", email="alice@example.test")),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]),
        ):
            fields = self.client.get(reverse("api-settings-detail")).json()["security"]["password"]["form"]["fields"]
            refused = self.client.post(
                reverse("api-settings-password"),
                {"current_password": "old", "new_password": "Sh0rt!7", "confirm_new_password": "Sh0rt!7"},
            )

        # The page states the length from this attribute.
        self.assertEqual(next(field for field in fields if field["name"] == "new_password")["attrs"]["minlength"], "12")
        self.assertIn("new_password", refused.json()["errors"])

    def test_expired_password(self) -> None:
        with patch("core.views_auth.build_freeipa_client", autospec=True) as ipa_client:
            response = self.client.post(
                reverse("api-password-expired"),
                {
                    "username": "alice",
                    "current_password": "old",
                    "new_password": "S3curePassword!",
                    "confirm_new_password": "other",
                },
            )

        self._assert_refused_on(response, "confirm_new_password")
        ipa_client.assert_not_called()

    def test_password_reset(self) -> None:
        token = make_password_reset_token({"u": "alice", "e": "alice@example.test", "lpc": ""})
        user = SimpleNamespace(username="alice", email="alice@example.test", last_password_change="")
        lookup_client = SimpleNamespace(otptoken_find=Mock(return_value={"result": []}), user_mod=Mock())

        with (
            patch("core.views_auth.find_user_for_password_reset", autospec=True, return_value=user),
            patch("core.views_auth.FreeIPAUser.get_client", autospec=True, return_value=lookup_client),
        ):
            response = self.client.post(
                f'{reverse("api-password-reset-confirm")}?token={token}',
                {"password": "S3curePassword!", "password_confirm": "other"},
            )

        self._assert_refused_on(response, "password_confirm")
        lookup_client.user_mod.assert_not_called()

    def test_registration(self) -> None:
        token = make_registration_activation_token({"u": "alice", "e": "alice@example.test"})
        ipa_client = SimpleNamespace(
            stageuser_show=Mock(return_value={"result": {"uid": ["alice"], "mail": ["alice@example.test"]}}),
            stageuser_activate=Mock(),
            user_mod=Mock(),
        )

        with patch("core.views_registration.FreeIPAUser.get_client", autospec=True, return_value=ipa_client):
            response = self.client.post(
                f'{reverse("api-register-activate")}?token={token}',
                {"password": "S3curePassword!", "password_confirm": "other"},
            )

        self._assert_refused_on(response, "password_confirm")
        ipa_client.stageuser_activate.assert_not_called()
        ipa_client.user_mod.assert_not_called()
