
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from core.forms_registration import PasswordSetForm, RegistrationForm
from core.forms_security import PasswordConfirmationMixin, make_password_confirmation_field, make_password_field
from core.models import AccountDeletionRequest, MembershipLog, MembershipRequest, MembershipType
from core.tests.utils_test_data import ensure_core_categories


class RegistrationFormValidationTests(TestCase):
    def test_names_reject_characters_that_make_lures(self):
        # Names are echoed in the validation mail sent to the address the registrant picks.
        for field in ("first_name", "last_name"):
            for name in ("Visit https://evil.example", "bob@evil.example", "<b>Bob</b>"):
                with self.subTest(field=field, name=name):
                    form = RegistrationForm(
                        data={
                            "username": "alice-smith",
                            "first_name": "Alice",
                            "last_name": "User",
                            "email": "alice@example.com",
                            "over_16": "on",
                            field: name,
                        }
                    )
                    self.assertFalse(form.is_valid())
                    self.assertIn(field, form.errors)

    def test_username_rejects_reserved_names(self):
        for username in ("administrator", "security", "almalinux", "postmaster"):
            with self.subTest(username=username):
                form = RegistrationForm(
                    data={
                        "username": username,
                        "first_name": "Alice",
                        "last_name": "User",
                        "email": "alice@example.com",
                        "over_16": "on",
                    }
                )

                self.assertFalse(form.is_valid())
                self.assertEqual(form.errors["username"], ["This username is reserved."])

    def test_username_rejects_too_short_invalid_value_when_profanity_validation_disabled(self):
        form = RegistrationForm(
            data={
                "username": "shit",
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.com",
                "over_16": "on",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("username", form.errors)

    def test_username_non_ascii_uses_username_validation_when_profanity_validation_disabled(self):
        form = RegistrationForm(
            data={
                "username": "мразь",
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.com",
                "over_16": "on",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("username", form.errors)
        self.assertFalse(any("disallowed language" in message.lower() for message in form.errors["username"]))

    def test_username_profanity_like_value_is_allowed_when_validation_disabled(self):
        form = RegistrationForm(
            data={
                "username": "fuckputin",
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.com",
                "over_16": "on",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["username"], "fuckputin")

    def test_first_name_profanity_like_value_is_allowed_when_validation_disabled(self):
        form = RegistrationForm(
            data={
                "username": "alice",
                "first_name": "shit",
                "last_name": "User",
                "email": "alice@example.com",
                "over_16": "on",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["first_name"], "shit")

    def test_last_name_profanity_like_value_is_allowed_when_validation_disabled(self):
        form = RegistrationForm(
            data={
                "username": "alice",
                "first_name": "Alice",
                "last_name": "shit",
                "email": "alice@example.com",
                "over_16": "on",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["last_name"], "shit")

    def test_email_profanity_like_value_is_allowed_when_validation_disabled(self):
        form = RegistrationForm(
            data={
                "username": "alice",
                "first_name": "Alice",
                "last_name": "User",
                "email": "shit@example.com",
                "over_16": "on",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["email"], "shit@example.com")

    def test_username_hate_speech_detector_is_skipped_when_validation_disabled(self):
        with patch("core.profanity._detects_hate_speech", autospec=True, return_value=True) as detect_hate_speech:
            form = RegistrationForm(
                data={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "email": "alice@example.com",
                    "over_16": "on",
                }
            )

            self.assertTrue(form.is_valid(), form.errors)

        detect_hate_speech.assert_not_called()

    def _unavailable_errors(self, username: str) -> list[str]:
        form = RegistrationForm(
            data={
                "username": username,
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.com",
                "over_16": "on",
            }
        )
        self.assertFalse(form.is_valid())
        return form.errors["username"]

    def test_username_with_completed_deletion_is_unavailable(self):
        AccountDeletionRequest.objects.create(
            username="oldalice",
            status=AccountDeletionRequest.Status.completed,
            reason_category=AccountDeletionRequest.ReasonCategory.privacy,
        )

        self.assertEqual(self._unavailable_errors("oldalice"), ["This username is not available."])

    def test_username_with_membership_log_is_unavailable(self):
        ensure_core_categories()
        membership_type = MembershipType.objects.get(code="individual")
        MembershipLog.create_for_approval(
            actor_username="reviewer", membership_type=membership_type, target_username="oldalice"
        )

        self.assertEqual(self._unavailable_errors("oldalice"), ["This username is not available."])

    def test_username_with_membership_request_is_unavailable(self):
        ensure_core_categories()
        MembershipRequest.objects.create(requested_username="oldalice", membership_type_id="individual")

        self.assertEqual(self._unavailable_errors("oldalice"), ["This username is not available."])

    def test_username_with_only_a_pending_deletion_is_still_available(self):
        AccountDeletionRequest.objects.create(
            username="oldalice",
            status=AccountDeletionRequest.Status.pending_review,
            reason_category=AccountDeletionRequest.ReasonCategory.privacy,
        )
        form = RegistrationForm(
            data={
                "username": "oldalice",
                "first_name": "Alice",
                "last_name": "User",
                "email": "alice@example.com",
                "over_16": "on",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)


class PasswordSetFormConsolidationTests(SimpleTestCase):
    def test_password_set_form_uses_shared_password_confirmation_mixin(self) -> None:
        self.assertTrue(issubclass(PasswordSetForm, PasswordConfirmationMixin))

    def test_password_set_form_enforces_the_freeipa_minimum_length(self) -> None:
        with patch("core.forms_security.password_min_length", autospec=True, return_value=8):
            form = PasswordSetForm(data={"password": "Sh0rt!7", "password_confirm": "Sh0rt!7"})
            self.assertFalse(form.is_valid())
            self.assertIn("password", form.errors)
            self.assertEqual(form.fields["password"].widget.attrs["minlength"], "8")

            form = PasswordSetForm(data={"password": "Longer!8", "password_confirm": "Longer!8"})
            self.assertTrue(form.is_valid(), form.errors)

    def test_password_set_form_rejects_weak_passwords(self) -> None:
        user = User(username="alice-smith", email="alice@example.com")
        with patch("core.forms_security.password_min_length", autospec=True, return_value=8):
            for weak in ("password", "12345678", "alice-smith", "alice-smith1"):
                with self.subTest(password=weak):
                    form = PasswordSetForm(
                        data={"password": weak, "password_confirm": weak}, password_user=user
                    )
                    self.assertFalse(form.is_valid())
                    self.assertIn("password", form.errors)

            strong = "t7#Kw9!zQm2v"
            form = PasswordSetForm(data={"password": strong, "password_confirm": strong}, password_user=user)
            self.assertTrue(form.is_valid(), form.errors)

    def test_password_set_form_uses_shared_password_field_definitions(self) -> None:
        with patch("core.forms_security.password_min_length", autospec=True, return_value=8):
            form = PasswordSetForm()
        expected_password = make_password_field(
            label="Password",
            min_length=8,
            max_length=122,
            help_text="Choose a strong password.",
        )
        expected_confirm = make_password_confirmation_field(
            label="Confirm password",
            min_length=8,
            max_length=122,
        )

        self.assertEqual(form.fields["password"].label, expected_password.label)
        self.assertEqual(form.fields["password"].help_text, expected_password.help_text)
        self.assertEqual(form.fields["password"].min_length, expected_password.min_length)
        self.assertEqual(form.fields["password"].max_length, expected_password.max_length)

        self.assertEqual(form.fields["password_confirm"].label, expected_confirm.label)
        self.assertEqual(form.fields["password_confirm"].help_text, expected_confirm.help_text)
        self.assertEqual(form.fields["password_confirm"].min_length, expected_confirm.min_length)
        self.assertEqual(form.fields["password_confirm"].max_length, expected_confirm.max_length)