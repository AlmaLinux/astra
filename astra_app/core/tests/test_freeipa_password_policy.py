from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.test import TestCase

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
