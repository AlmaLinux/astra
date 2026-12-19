
import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from django.test import RequestFactory, TestCase

from core import views_users
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import request_with_session


class ProfileTimezoneDisplayTests(TestCase):
    def test_user_profile_detail_prefers_freeipa_fasTimezone_for_display(self):
        factory = RequestFactory()
        request = factory.get("/")
        request_with_session(request)

        setattr(
            request,
            "user",
            cast(
                Any,
                SimpleNamespace(
                    is_authenticated=True,
                    get_username=lambda: "alice",
                    username="alice",
                    email="a@example.org",
                ),
            ),
        )

        fake_user = FreeIPAUser(
            "alice",
            user_data={
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["a@example.org"],
                "fasTimezone": ["Europe/Paris"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.views_users._get_full_user", autospec=True, return_value=fake_user),
            patch("core.views_users._is_membership_committee_viewer", autospec=True, return_value=False),
            patch("core.views_users.FreeIPAGroup.all", autospec=True, return_value=[]),
            patch("core.views_users.has_enabled_agreements", autospec=True, return_value=False),
            patch(
                "core.views_users.membership_review_permissions",
                autospec=True,
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            response = views_users.user_profile_detail_api(request, "alice")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["summary"]["timezone_name"], "Europe/Paris")
        self.assertNotIn("currentTimeLabel", payload["summary"])
