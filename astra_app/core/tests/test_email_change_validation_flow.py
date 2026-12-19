
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import RateLimitCounter
from core.tests.utils_test_data import ensure_core_categories, ensure_email_templates


class EmailChangeValidationFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        ensure_core_categories()
        ensure_email_templates()

    def setUp(self):
        super().setUp()
        cache.clear()
        self.factory = RequestFactory()
        self._agreements_enabled_patcher = patch(
            "core.views_settings.has_enabled_agreements",
            autospec=True,
            return_value=False,
        )
        self._agreements_enabled_patcher.start()
        self.addCleanup(self._agreements_enabled_patcher.stop)

    def _add_session_and_messages(self, request):
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        setattr(request, "_messages", FallbackStorage(request))
        return request

    def _auth_user(self, username: str = "alice"):
        return SimpleNamespace(is_authenticated=True, get_username=lambda: username)

    def _post_new_email(self, *, username: str, address: str):
        from core import views_settings

        fu = FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["old@example.org"],
                "fasRHBZEmail": [""],
                "fasstatusnote": ["US"],
            },
        )
        request = self.factory.post("/api/v1/settings/emails", data={"mail": address, "fasRHBZEmail": ""})
        self._add_session_and_messages(request)
        request.user = self._auth_user(username)
        with patch("core.views_settings._get_full_user", autospec=True, return_value=fu):
            return views_settings.settings_emails_api(request)

    @override_settings(SECRET_KEY="test-secret", AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=2)
    def test_repeated_email_change_requests_are_limited_per_user(self):
        # Re-posting the same address, or a fresh one each time, must not keep sending mail.
        for addresses in (["new@example.org"] * 3, [f"new{i}@example.org" for i in range(3)]):
            with self.subTest(addresses=addresses):
                RateLimitCounter.objects.all().delete()
                with patch("core.views_settings.queue_templated_email", autospec=True) as send_mock:
                    statuses = [self._post_new_email(username="alice", address=a).status_code for a in addresses]
                self.assertEqual(statuses, [200, 200, 429])
                self.assertEqual(send_mock.call_count, 2)

    @override_settings(SECRET_KEY="test-secret", AUTH_RATE_LIMIT_VALIDATION_MAIL_LIMIT=2)
    def test_one_address_is_limited_across_users(self):
        with patch("core.views_settings.queue_templated_email", autospec=True) as send_mock:
            statuses = [
                self._post_new_email(username=username, address=address).status_code
                for username, address in (
                    ("alice", "victim@example.org"),
                    ("bob", "Victim@Example.org"),
                    ("carol", " victim@example.org"),
                )
            ]
        self.assertEqual(statuses, [200, 200, 429])
        self.assertEqual(send_mock.call_count, 2)

    def test_settings_email_validation_template_exists(self):
        from post_office.models import EmailTemplate

        self.assertTrue(EmailTemplate.objects.filter(name="settings-email-validation").exists())

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_emails_post_sends_validation_email_and_defers_update(self):
        from core import views_settings

        fu = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["old@example.org"],
                "fasRHBZEmail": [""],
                # Settings changes are gated by having a valid country.
                "fasstatusnote": ["US"],
            },
        )

        request = self.factory.post(
            "/api/v1/settings/emails",
            data={"mail": "new@example.org", "fasRHBZEmail": ""},
        )
        self._add_session_and_messages(request)
        request.user = self._auth_user("alice")

        with patch("core.views_settings._get_full_user", autospec=True, return_value=fu):
            with patch("core.views_settings._update_user_attrs", autospec=True) as update_mock:
                with patch("core.views_settings.user_email_context", autospec=True, return_value={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "full_name": "Alice User",
                    "email": "old@example.org",
                }):
                    with patch("core.views_settings.queue_templated_email", autospec=True) as send_mock:
                        update_mock.return_value = ([], True)
                        resp = views_settings.settings_emails_api(request)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            json.loads(resp.content),
            {"ok": True, "changed": False, "skipped_fields": [], "validation_sent": True},
        )
        update_mock.assert_not_called()
        self.assertEqual(send_mock.call_count, 1)
        self.assertEqual(send_mock.call_args.kwargs.get("template_name"), "settings-email-validation")

        ctx = send_mock.call_args.kwargs.get("context") or {}
        self.assertEqual(ctx.get("username"), "alice")
        self.assertIn("first_name", ctx)
        self.assertIn("last_name", ctx)
        self.assertIn("full_name", ctx)
        self.assertNotIn("displayname", ctx)
        self.assertEqual(ctx.get("email_to_validate"), "new@example.org")
        self.assertIn("validate_url", ctx)
        self.assertRegex(str(ctx.get("valid_until_utc", "")), r"^[A-Z][a-z]{2} \d{2}, \d{4} \d{2}:\d{2} \(UTC\)$")

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_emails_reuses_verified_mail_for_bugzilla_without_new_validation(self):
        from core import views_settings

        # User has a verified primary email already.
        fu = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["verified@example.org"],
                "fasRHBZEmail": [""],
                "fasstatusnote": ["US"],
            },
        )

        request = self.factory.post(
            "/api/v1/settings/emails",
            data={"mail": "verified@example.org", "fasRHBZEmail": "verified@example.org"},
        )
        self._add_session_and_messages(request)
        request.user = self._auth_user("alice")

        with patch("core.views_settings._get_full_user", autospec=True, return_value=fu):
            with patch("core.views_settings._update_user_attrs", autospec=True) as update_mock:
                with patch("core.views_settings.user_email_context", autospec=True, return_value={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "full_name": "Alice User",
                    "email": "verified@example.org",
                }):
                    with patch("core.views_settings.queue_templated_email", autospec=True) as send_mock:
                        update_mock.return_value = ([], True)
                        resp = views_settings.settings_emails_api(request)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            json.loads(resp.content),
            {"ok": True, "changed": True, "skipped_fields": [], "validation_sent": False},
        )
        update_mock.assert_called_once()
        send_mock.assert_not_called()

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_emails_reuses_verified_bugzilla_for_mail_without_new_validation(self):
        from core import views_settings

        # User has a verified Bugzilla email already.
        fu = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["old@example.org"],
                "fasRHBZEmail": ["verified-bz@example.org"],
                "fasstatusnote": ["US"],
            },
        )

        request = self.factory.post(
            "/api/v1/settings/emails",
            data={
                "mail": "verified-bz@example.org",
                "fasRHBZEmail": "verified-bz@example.org",
            },
        )
        self._add_session_and_messages(request)
        request.user = self._auth_user("alice")

        with patch("core.views_settings._get_full_user", autospec=True, return_value=fu):
            with patch("core.views_settings._update_user_attrs", autospec=True) as update_mock:
                with patch("core.views_settings.user_email_context", autospec=True, return_value={
                    "username": "alice",
                    "first_name": "Alice",
                    "last_name": "User",
                    "full_name": "Alice User",
                    "email": "verified@example.org",
                }):
                    with patch("core.views_settings.queue_templated_email", autospec=True) as send_mock:
                        update_mock.return_value = ([], True)
                        resp = views_settings.settings_emails_api(request)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            json.loads(resp.content),
            {"ok": True, "changed": True, "skipped_fields": [], "validation_sent": False},
        )
        update_mock.assert_called_once()
        send_mock.assert_not_called()

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_email_validate_get_and_post_applies_change(self):
        from core import views_settings
        from core.tokens import make_settings_email_validation_token

        token = make_settings_email_validation_token(
            {"p": "settings-email-validate", "u": "alice", "a": "mail", "v": "new@example.org"}
        )

        request_get = self.factory.get(f"/settings/emails/validate/?token={token}")
        self._add_session_and_messages(request_get)
        request_get.user = self._auth_user("alice")

        fu = SimpleNamespace(
            username="alice",
            email="old@example.org",
            is_authenticated=True,
            _user_data={"mail": ["old@example.org"], "fasstatusnote": ["US"]},
        )

        # The page is a thin shell: the Vue reads the token from its URL and asks the detail API about it.
        with patch(
            "core.views_settings._get_full_user",
            autospec=True,
            side_effect=AssertionError("the page shell must not load the FreeIPA user"),
        ):
            resp_get = views_settings.settings_email_validate(request_get)

        self.assertEqual(resp_get.status_code, 200)
        html = resp_get.content.decode("utf-8")
        self.assertIn('data-settings-email-validation-root=""', html)
        self.assertIn(
            f'data-settings-email-validation-submit-url="{reverse("api-settings-email-validate")}"',
            html,
        )
        self.assertIn(
            f'data-settings-email-validation-detail-url="{reverse("api-settings-email-validate-detail")}"',
            html,
        )
        self.assertNotIn(token, html)
        self.assertIn('data-settings-email-validation-username="alice"', html)
        self.assertIn('id="settings-email-validation-route-config"', html)

        request_detail = self.factory.get(reverse("api-settings-email-validate-detail"), data={"token": token})
        request_detail.user = self._auth_user("alice")
        with (
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_utils.has_enabled_agreements", autospec=True, return_value=False),
        ):
            resp_detail = views_settings.settings_email_validate_detail_api(request_detail)

        self.assertEqual(resp_detail.status_code, 200)
        self.assertEqual(
            json.loads(resp_detail.content),
            {
                "email": "new@example.org",
                "email_type": "primary",
                "tabs": ["profile", "emails", "keys", "security", "privacy", "membership"],
            },
        )

        # The page is a GET-only shell; confirmation goes through the API.
        request_page_post = self.factory.post(f"/settings/emails/validate/?token={token}")
        self._add_session_and_messages(request_page_post)
        request_page_post.user = self._auth_user("alice")
        with patch("core.views_settings._update_user_attrs", autospec=True) as page_update_mock:
            resp_page_post = views_settings.settings_email_validate(request_page_post)
        self.assertEqual(resp_page_post.status_code, 405)
        page_update_mock.assert_not_called()

        request_post = self.factory.post(reverse("api-settings-email-validate"), data={"token": token})
        request_post.user = self._auth_user("alice")

        with patch("core.views_settings._get_full_user", autospec=True, return_value=fu):
            with patch("core.views_settings._update_user_attrs", autospec=True) as update_mock:
                resp_post = views_settings.settings_email_validate_api(request_post)

        self.assertEqual(resp_post.status_code, 200)
        self.assertEqual(json.loads(resp_post.content), {"ok": True})
        update_mock.assert_called_once()
        self.assertEqual(update_mock.call_args.args[0], "alice")
        self.assertEqual(update_mock.call_args.kwargs["direct_updates"], {"o_mail": "new@example.org"})

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_email_validate_api_applies_bugzilla_email_via_setattr(self) -> None:
        from core import views_settings
        from core.tokens import make_settings_email_validation_token

        token = make_settings_email_validation_token(
            {"p": "settings-email-validate", "u": "alice", "a": "fasRHBZEmail", "v": "new-bz@example.org"}
        )
        fu = SimpleNamespace(
            username="alice",
            email="old@example.org",
            is_authenticated=True,
            _user_data={"mail": ["old@example.org"], "fasstatusnote": ["US"]},
        )
        request = self.factory.post(reverse("api-settings-email-validate"), data={"token": token})
        request.user = self._auth_user("alice")

        with (
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings._update_user_attrs", autospec=True) as update_mock,
        ):
            response = views_settings.settings_email_validate_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(update_mock.call_args.kwargs["setattrs"], ["fasRHBZEmail=new-bz@example.org"])

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_email_validate_rejects_reused_token_before_second_freeipa_update(self) -> None:
        from core import views_settings
        from core.tokens import make_settings_email_validation_token

        token = make_settings_email_validation_token(
            {"p": "settings-email-validate", "u": "alice", "a": "mail", "v": "new@example.org"}
        )
        fu = SimpleNamespace(
            username="alice",
            email="old@example.org",
            is_authenticated=True,
            _user_data={"mail": ["old@example.org"], "fasstatusnote": ["US"]},
        )

        first_request = self.factory.post(reverse("api-settings-email-validate"), data={"token": token})
        first_request.user = self._auth_user("alice")
        second_request = self.factory.post(reverse("api-settings-email-validate"), data={"token": token})
        second_request.user = self._auth_user("alice")

        with (
            patch("core.views_settings._get_full_user", autospec=True, return_value=fu),
            patch("core.views_settings._update_user_attrs", autospec=True) as update_mock,
        ):
            first_response = views_settings.settings_email_validate_api(first_request)
            second_response = views_settings.settings_email_validate_api(second_request)

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 400)
        update_mock.assert_called_once()
        self.assertEqual(
            json.loads(second_response.content),
            {
                "ok": False,
                "error": "This validation link is no longer valid. Please request a new validation email.",
            },
        )

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_email_validate_api_rejects_missing_and_tampered_tokens(self) -> None:
        from core import views_settings
        from core.tokens import make_settings_email_validation_token

        token = make_settings_email_validation_token(
            {"p": "settings-email-validate", "u": "alice", "a": "mail", "v": "new@example.org"}
        )
        cases = [
            ({}, "No token provided, please check your email validation link."),
            ({"token": f"{token}tampered"}, "The token is invalid, please request a new validation email."),
        ]
        for data, error in cases:
            with self.subTest(error=error):
                request = self.factory.post(reverse("api-settings-email-validate"), data=data)
                request.user = self._auth_user("alice")
                with patch("core.views_settings._update_user_attrs", autospec=True) as update_mock:
                    response = views_settings.settings_email_validate_api(request)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(json.loads(response.content), {"ok": False, "error": error})
                update_mock.assert_not_called()

    def test_settings_email_validate_api_rejects_non_post(self) -> None:
        from core import views_settings

        request = self.factory.get(reverse("api-settings-email-validate"))
        request.user = self._auth_user("alice")

        response = views_settings.settings_email_validate_api(request)

        self.assertEqual(response.status_code, 405)
        self.assertEqual(json.loads(response.content), {"ok": False, "error": "Method not allowed."})

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_email_validate_detail_api_returns_data_only_payload(self):
        from core import views_settings
        from core.tokens import make_settings_email_validation_token

        token = make_settings_email_validation_token(
            {"p": "settings-email-validate", "u": "alice", "a": "fasRHBZEmail", "v": "new-bz@example.org"}
        )

        request = self.factory.get(reverse("api-settings-email-validate-detail"), data={"token": token})
        request.user = self._auth_user("alice")

        fu = SimpleNamespace(
            username="alice",
            email="old@example.org",
            is_authenticated=True,
            _user_data={"mail": ["old@example.org"], "fasstatusnote": ["US"]},
        )

        with patch("core.views_settings._get_full_user", autospec=True, return_value=fu):
            response = views_settings.settings_email_validate_detail_api(request)

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["email"], "new-bz@example.org")
        self.assertEqual(payload["email_type"], "bugzilla")

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_email_validate_detail_api_rejects_bad_tokens_and_freeipa_outage(self) -> None:
        from core import views_settings
        from core.tokens import make_settings_email_validation_token

        token = make_settings_email_validation_token(
            {"p": "settings-email-validate", "u": "alice", "a": "mail", "v": "new@example.org"}
        )
        cases = [
            ({}, None, 400, "No token provided, please check your email validation link."),
            ({"token": f"{token}tampered"}, None, 400, "The token is invalid, please request a new validation email."),
            ({"token": token}, None, 503, "Unable to load your FreeIPA profile."),
        ]
        for data, fu, status, error in cases:
            with self.subTest(error=error):
                request = self.factory.get(reverse("api-settings-email-validate-detail"), data=data)
                request.user = self._auth_user("alice")
                with patch("core.views_settings._get_full_user", autospec=True, return_value=fu):
                    response = views_settings.settings_email_validate_detail_api(request)

                self.assertEqual(response.status_code, status)
                self.assertEqual(json.loads(response.content), {"ok": False, "error": error})

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_email_validate_page_renders_shell_for_invalid_token(self) -> None:
        from core import views_settings

        request = self.factory.get("/settings/emails/validate/?token=not-a-token")
        self._add_session_and_messages(request)
        request.user = self._auth_user("alice")

        response = views_settings.settings_email_validate(request)

        # The Vue reports the token problem it gets from the detail API.
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-settings-email-validation-root=""')

    @override_settings(SECRET_KEY="test-secret", EMAIL_VALIDATION_TOKEN_TTL_SECONDS=3600)
    def test_settings_email_validate_rejects_wrong_user(self):
        from core import views_settings
        from core.tokens import make_settings_email_validation_token

        token = make_settings_email_validation_token(
            {"p": "settings-email-validate", "u": "bob", "a": "mail", "v": "bob-new@example.org"}
        )

        detail_request = self.factory.get(reverse("api-settings-email-validate-detail"), data={"token": token})
        detail_request.user = self._auth_user("alice")
        detail_response = views_settings.settings_email_validate_detail_api(detail_request)
        self.assertEqual(detail_response.status_code, 403)
        self.assertEqual(
            json.loads(detail_response.content),
            {"ok": False, "error": "This token does not belong to you."},
        )

        api_request = self.factory.post(reverse("api-settings-email-validate"), data={"token": token})
        api_request.user = self._auth_user("alice")
        with patch("core.views_settings._update_user_attrs", autospec=True) as update_mock:
            api_response = views_settings.settings_email_validate_api(api_request)

        self.assertEqual(api_response.status_code, 403)
        self.assertEqual(
            json.loads(api_response.content),
            {"ok": False, "error": "This token does not belong to you."},
        )
        update_mock.assert_not_called()
