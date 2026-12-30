import re
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from python_freeipa import exceptions

from core.freeipa.auth_backend import INVALID_CREDENTIALS_MESSAGE


def _post(identifier: str, client: Client | None = None):
    return (client or Client()).post("/login/", data={"username": identifier, "password": "guess"})


@override_settings(TRUSTED_PROXY_HOPS=0)
class LoginUnknownIdentifierTests(TestCase):
    """An identifier that names no account must look exactly like a wrong password."""

    def test_unknown_identifier_and_wrong_password_give_the_same_message(self) -> None:
        with (
            patch("core.auth_throttle.time.sleep"),
            patch("core.auth_throttle.FreeIPAUser.find_by_email", autospec=True, return_value=None),
        ):
            unknown_email = _post("nobody@example.invalid")
            principal = _post("alex@ALMALINUX.ORG")
        with patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            side_effect=exceptions.InvalidSessionPassword("bad", 401),
        ):
            wrong_password = _post("alex")

        for response in (unknown_email, principal, wrong_password):
            self.assertEqual(response.context["form"].non_field_errors(), [INVALID_CREDENTIALS_MESSAGE])

        # The whole page, not only the message: nothing but what was typed may differ.
        pages = {
            re.sub(r'(csrfmiddlewaretoken" value=|nonce=)"[^"]*"', "", response.content.decode()).replace(
                typed, "TYPED"
            )
            for typed, response in (
                ("nobody@example.invalid", unknown_email),
                ("alex@ALMALINUX.ORG", principal),
                ("alex", wrong_password),
            )
        }
        self.assertEqual(len(pages), 1)
