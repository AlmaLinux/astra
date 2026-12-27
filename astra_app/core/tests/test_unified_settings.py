import json
from types import SimpleNamespace
from typing import override
from unittest.mock import patch

from django.test import RequestFactory, TestCase
from django.urls import reverse

from core.tests.utils_test_data import request_with_session


class UnifiedSettingsTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        # The settings payload asks FreeIPA for the OTP tokens and the password policy; neither is under test here.
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]))
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))

    def _auth_user(self, username: str = "alice"):
        return SimpleNamespace(is_authenticated=True, get_username=lambda: username, email=f"{username}@example.org")

    def _fake_user(self, email: str = "a@example.org") -> SimpleNamespace:
        return SimpleNamespace(
            username="alice",
            first_name="Alice",
            last_name="User",
            full_name="Alice User",
            email=email,
            is_authenticated=True,
            groups_list=[],
            _user_data={
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "mail": [email],
                "fasstatusnote": ["US"],
            },
        )

    def _settings_detail(self, query: str, fake_user: SimpleNamespace) -> dict[str, object]:
        from core.views_settings.shell import settings_detail_api

        request = request_with_session(RequestFactory().get(f"{reverse('api-settings-detail')}{query}"))
        request.user = self._auth_user("alice")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=fake_user):
            response = settings_detail_api(request)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)

    def test_settings_detail_exposes_registry_driven_tabs(self):
        from core.settings_tabs import SETTINGS_TAB_REGISTRY

        with (
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.views_settings.shell.list_agreements_for_user", autospec=True, return_value=[]),
        ):
            payload = self._settings_detail("?tab=agreements", self._fake_user())

        self.assertEqual(payload["active_tab"], "agreements")
        self.assertEqual(payload["tabs"], [tab.tab_id for tab in SETTINGS_TAB_REGISTRY])
        # OTP + Password are merged into Security.
        self.assertNotIn("otp", payload["tabs"])
        self.assertNotIn("password", payload["tabs"])

    def test_settings_root_renders_unified_settings_shell(self):
        from core.views_settings.shell import settings_root

        request = RequestFactory().get("/settings/")
        request.user = self._auth_user("alice")

        with patch("core.views_settings.shell.render", autospec=True) as render:
            settings_root(request)

        self.assertEqual(render.call_args.args[1], "core/settings_shell.html")
        context = render.call_args.args[2]
        self.assertIn("settings_route_config", context)

    def test_settings_detail_sets_email_is_blacklisted_flag(self):
        from django_ses.models import BlacklistedEmail

        blacklisted_email = "a@example.org"
        BlacklistedEmail.objects.create(email=blacklisted_email)

        with patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False):
            payload = self._settings_detail("?tab=emails", self._fake_user(blacklisted_email))

        self.assertTrue(payload["emails"]["email_is_blacklisted"])
