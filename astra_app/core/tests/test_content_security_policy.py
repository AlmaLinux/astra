import re

from django.test import TestCase, override_settings

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users

_REPORT_ONLY = "Content-Security-Policy-Report-Only"
_INLINE_SCRIPT = re.compile(r"<script(?P<attrs>[^>]*)>", re.IGNORECASE)


class ContentSecurityPolicyTests(TestCase):
    def _get_groups_page(self, path: str = "/groups/"):
        username = "admin"
        login_as_freeipa(self.client, username)
        freeipa_user = FreeIPAUser(
            username,
            {"uid": [username], "givenname": ["A"], "sn": ["Dmin"], "mail": ["admin@example.com"]},
        )
        with patch_freeipa_users(freeipa_user):
            return self.client.get(path)

    @override_settings(
        SENTRY_DSN="https://public@example.ingest.sentry.io/1",
        SENTRY_TRACES_SAMPLE_RATE=0.25,
        SENTRY_REPLAY_SESSION_SAMPLE_RATE=0.0,
        SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE=0.0,
    )
    def test_pages_are_report_only_and_every_inline_script_carries_the_nonce(self) -> None:
        response = self._get_groups_page()

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Content-Security-Policy", response.headers)
        policy = response.headers[_REPORT_ONLY]
        nonce_match = re.search(r"script-src [^;]*'nonce-([^']+)'", policy)
        self.assertIsNotNone(nonce_match, msg=policy)
        nonce = nonce_match.group(1)

        html = response.content.decode()
        inline_scripts = [
            match.group("attrs")
            for match in _INLINE_SCRIPT.finditer(html)
            if "src=" not in match.group("attrs") and "application/json" not in match.group("attrs")
        ]
        # Label cleanup and theme sync (Sentry init lives in the sentryBrowser bundle).
        self.assertGreaterEqual(len(inline_scripts), 2)
        for attrs in inline_scripts:
            self.assertIn(f'nonce="{nonce}"', attrs)

    def test_admin_is_exempt_while_the_policy_is_report_only(self) -> None:
        response = self._get_groups_page("/admin/")

        self.assertNotIn(_REPORT_ONLY, response.headers)
        self.assertNotIn("Content-Security-Policy", response.headers)

    def test_browser_translate_logo_is_allowed_without_opening_the_whole_host(self) -> None:
        policy = self.client.get("/register/").headers[_REPORT_ONLY]
        img_src = next(d for d in policy.split("; ") if d.startswith("img-src ")).split()[1:]
        # A CSP source whose path ends in "/" matches every URL below it.
        allowed_prefixes = tuple(s for s in img_src if s.startswith("https://") and s.endswith("/"))

        logo = (
            "https://www.gstatic.com/images/branding/productlogos/translate_2026/v1/web-24dp/"
            "logo_translate_2026_color_2x_web_24dp.png"
        )
        self.assertTrue(logo.startswith(allowed_prefixes), msg=policy)
        self.assertNotIn("https://www.gstatic.com", img_src)
