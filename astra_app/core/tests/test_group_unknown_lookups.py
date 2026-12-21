from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.group import FreeIPAGroup
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users

_NOT_FOUND = {"count": 0, "result": []}


class UnknownGroupLookupTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def test_an_unknown_group_is_looked_up_once_until_the_miss_expires(self) -> None:
        with patch("core.freeipa.group.with_freeipa_service_client_retry", return_value=_NOT_FOUND) as lookup:
            first = FreeIPAGroup.get("no-such-group")
            second = FreeIPAGroup.get("no-such-group")

        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertEqual(lookup.call_count, 1)

    def test_an_empty_cn_is_refused_before_any_lookup(self) -> None:
        # FreeIPA reads an empty cn filter as "any group".
        with patch("core.freeipa.group.with_freeipa_service_client_retry") as lookup:
            for cn in ("", "  ", None):
                with self.subTest(cn=cn), self.assertRaises(ValueError):
                    FreeIPAGroup.get(cn)

        lookup.assert_not_called()

    def test_a_group_created_after_a_miss_is_found_at_once(self) -> None:
        with patch("core.freeipa.group.with_freeipa_service_client_retry", return_value=_NOT_FOUND):
            FreeIPAGroup.get("new-group")
        found = {"count": 1, "result": [{"cn": ["new-group"], "objectclass": ["fasgroup"]}]}

        with patch("core.freeipa.group.with_freeipa_service_client_retry", return_value=found):
            group = FreeIPAGroup.create("new-group")

        self.assertEqual(group.cn, "new-group")


@override_settings(TRUSTED_PROXY_HOPS=0, AUTH_RATE_LIMIT_FREEIPA_CLIENT_LIMIT=3)
class UnknownGroupBudgetTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch_freeipa_users(make_freeipa_user("alice")))
        login_as_freeipa(self.client, "alice")

    def test_made_up_group_names_spend_the_clients_freeipa_budget(self) -> None:
        with patch("core.freeipa.group.with_freeipa_service_client_retry", return_value=_NOT_FOUND) as lookup:
            statuses = [
                self.client.get(reverse("api-group-detail-info", args=[f"made-up-{index}"])).status_code
                for index in range(4)
            ]
            repeat = self.client.get(reverse("api-group-detail-info", args=["made-up-0"])).status_code

        self.assertEqual(statuses, [404, 404, 404, 429])
        self.assertEqual(lookup.call_count, 3)
        # The cached miss costs neither a lookup nor budget.
        self.assertEqual(repeat, 404)
