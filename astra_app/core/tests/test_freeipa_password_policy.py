from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from python_freeipa import exceptions

from core.forms_registration import PasswordSetForm
from core.freeipa.password_policy import password_min_length


def _client(min_length: int = 8) -> SimpleNamespace:
    return SimpleNamespace(pwpolicy_show=Mock(return_value={"result": {"krbpwdminlength": [str(min_length)]}}))


class PasswordMinLengthTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def test_reads_the_policy_once_then_serves_it_from_the_cache(self) -> None:
        client = _client(10)
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            self.assertEqual(password_min_length(), 10)
            self.assertEqual(password_min_length(), 10)

        client.pwpolicy_show.assert_called_once_with(o_user=None)

    def test_asks_for_the_policy_in_force_for_a_user(self) -> None:
        client = _client(12)
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            self.assertEqual(password_min_length("alice"), 12)

        client.pwpolicy_show.assert_called_once_with(o_user="alice")

    def test_unreachable_freeipa_gives_none_and_is_retried_next_time(self) -> None:
        broken = SimpleNamespace(pwpolicy_show=Mock(side_effect=RuntimeError("down")))
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=broken):
            self.assertIsNone(password_min_length())

        working = _client(8)
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=working):
            self.assertEqual(password_min_length(), 8)


class StageUserPasswordPolicyTests(TestCase):
    """A stage user has no policy of its own: FreeIPA's per-user lookup raises NotFound for it."""

    def setUp(self) -> None:
        super().setUp()
        cache.clear()

    def test_registration_password_form_enforces_the_global_minimum(self) -> None:
        def pwpolicy_show(o_user: str | None = None) -> dict[str, object]:
            if o_user is not None:
                raise exceptions.NotFound("no such user")
            return {"result": {"krbpwdminlength": ["8"]}}

        client = SimpleNamespace(pwpolicy_show=Mock(side_effect=pwpolicy_show))
        with patch("core.freeipa.user.FreeIPAUser.get_client", autospec=True, return_value=client):
            form = PasswordSetForm(
                {"password": "Sh0rt!7", "password_confirm": "Sh0rt!7"},
                password_user=User(username="newbie", email="newbie@example.com"),
            )

            self.assertFalse(form.is_valid())
            self.assertIn("password", form.errors)

        client.pwpolicy_show.assert_called_once_with(o_user=None)
