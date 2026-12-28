
from unittest.mock import patch

from django.test import TestCase

from core.freeipa.user import FreeIPAUser


class FreeIPAUserInitialsSyncTests(TestCase):
    def test_create_sets_initials(self) -> None:
        calls: list[dict[str, object]] = []

        class DummyClient:
            def user_add(self, username, givenname, sn, cn, **kwargs):
                calls.append({"username": username, "givenname": givenname, "sn": sn, "cn": cn, "kwargs": kwargs})
                return {"result": {"uid": [username]}}

        def fake_retry(_get_client, fn):
            return fn(DummyClient())

        with (
            patch("core.freeipa.user.with_freeipa_service_client_retry", side_effect=fake_retry),
            patch("core.freeipa.user.FreeIPAUser.get", return_value=None),
            patch("core.freeipa.user.invalidate_users_list_cache"),
        ):
            FreeIPAUser.create("alice", first_name="Alice", last_name="User", email="a@example.com")

        self.assertTrue(calls)
        kwargs = calls[0]["kwargs"]
        self.assertEqual(kwargs.get("o_initials"), "AU")
