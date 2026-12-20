from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings


class CommonPasswordValidatorTests(SimpleTestCase):
    def test_common_password_rejected_outside_debug(self) -> None:
        with self.assertRaisesMessage(ValidationError, "This password is too common."):
            validate_password("password")

    @override_settings(DEBUG=True)
    def test_common_password_allowed_in_debug(self) -> None:
        validate_password("password")
