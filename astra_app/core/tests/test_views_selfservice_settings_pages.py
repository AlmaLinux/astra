import json
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from post_office.models import Email
from python_freeipa import exceptions

from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import _user_cache_key
from core.models import RateLimitCounter
from core.rate_limit import allow_request
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users, request_with_session, ssh_public_key
from core.views_settings.agreements import settings_agreement_sign_api
from core.views_settings.email_validation import settings_email_validate_api, settings_email_validate_detail_api
from core.views_settings.password import settings_password_api
from core.views_settings.profile import (
    settings_emails_api,
    settings_keys_api,
    settings_profile_api,
    settings_socials_api,
)
from core.views_settings.shell import settings_detail_api, settings_root
from core.views_utils import MSG_SERVICE_UNAVAILABLE

_COUNTRY_SAVED_WARNING = "Country was saved, but some profile fields are still invalid. Please fix the highlighted fields."


def _profile_data(**overrides: str) -> dict[str, str]:
    """A full profile-form submission with every field present, as the settings page sends it."""
    data = {
        "givenname": "Alice",
        "sn": "User",
        "country_code": "US",
        "fasPronoun": "",
        "fasLocale": "",
        "fasTimezone": "",
    }
    data.update(overrides)
    return data


def _fake_ipa_user(user_data: dict[str, list[object]]) -> SimpleNamespace:
    return SimpleNamespace(
        username="alice",
        first_name="Alice",
        last_name="User",
        full_name="Alice User",
        email="a@example.org",
        is_authenticated=True,
        groups_list=[],
        _user_data=user_data,
    )


def _json(response: HttpResponse) -> dict[str, object]:
    return json.loads(response.content)


class SelfServiceSettingsPagesTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self._agreements_enabled_patcher = patch(
            "core.views_settings.shell.has_enabled_agreements",
            autospec=True,
            return_value=False,
        )
        self._agreements_enabled_patcher.start()
        self.addCleanup(self._agreements_enabled_patcher.stop)
        # These tests are about the view, not about FreeIPA's minimum password length.
        min_length_patcher = patch("core.forms_security.password_min_length", autospec=True, return_value=None)
        min_length_patcher.start()
        self.addCleanup(min_length_patcher.stop)
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]))

    def _auth_user(self, username: str = "alice"):
        return SimpleNamespace(is_authenticated=True, get_username=lambda: username, email=f"{username}@example.org")

    def _api_post(self, path: str, data: dict[str, str]) -> HttpRequest:
        request = RequestFactory().post(path, data=data)
        request.user = self._auth_user("alice")
        SessionMiddleware(lambda r: None).process_request(request)
        return request

    def _settings_detail(self, fake_user: SimpleNamespace, query: str = "") -> dict[str, object]:
        request = request_with_session(RequestFactory().get(f"{reverse('api-settings-detail')}{query}"))
        request.user = self._auth_user("alice")
        with patch_freeipa_users(fake_user):
            response = settings_detail_api(request)
        self.assertEqual(response.status_code, 200)
        return _json(response)

    def _form_fields(self, form: object) -> dict[str, dict[str, object]]:
        return {field["name"]: field for field in form["fields"]}

    def test_settings_shell_is_thin_and_does_not_load_freeipa_user(self):
        request = RequestFactory().get("/settings/?tab=security")
        request_with_session(request)
        request.user = self._auth_user("alice")

        with patch(
            "core.freeipa.user.FreeIPAUser.get",
            side_effect=AssertionError("the page shell must not load the FreeIPA user"),
        ):
            response = settings_root(request)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")
        self.assertIn("data-settings-root", content)
        self.assertIn("src/entrypoints/settings.ts", content)
        self.assertIn('id="settings-route-config"', content)
        # The Vue appends the page's own query string (tab, agreement, highlight) to the detail endpoint.
        self.assertIn(f'data-settings-api-url="{reverse("api-settings-detail")}"', content)

    def test_settings_detail_lists_registry_tabs(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"], "fasstatusnote": ["US"]})

        with (
            patch("core.views_settings.shell.has_enabled_agreements", return_value=True),
            patch("core.views_settings.shell.list_agreements_for_user", autospec=True, return_value=[]),
        ):
            payload = self._settings_detail(fake_user, "?tab=security")

        self.assertEqual(payload["active_tab"], "security")
        self.assertEqual(
            payload["tabs"],
            ["profile", "emails", "socials", "keys", "security", "privacy", "agreements", "membership"],
        )

    def test_settings_detail_stays_usable_when_agreements_or_tokens_cannot_be_read(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"]})
        down = RuntimeError("FreeIPA down")

        for label, enabled, listing in (("check", down, None), ("listing", True, down)):
            with (
                self.subTest(failing=label),
                patch("core.views_settings.shell.has_enabled_agreements", side_effect=[enabled]),
                patch("core.views_settings.shell.list_agreements_for_user", side_effect=listing),
                patch("core.freeipa.user.FreeIPAUser.otp_tokens", side_effect=down),
            ):
                payload = self._settings_detail(fake_user, "?tab=agreements")

                self.assertNotIn("agreements", payload["tabs"])
                self.assertEqual(payload["active_tab"], "profile")

    def test_settings_root_rejects_post(self) -> None:
        request = RequestFactory().post("/settings/", data={"tab": "profile", "givenname": "Alicia"})
        request_with_session(request)
        request.user = self._auth_user("alice")

        with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
            response = settings_root(request)

        self.assertEqual(response.status_code, 405)
        mocked_update.assert_not_called()

    def test_settings_mutation_apis_reject_get(self) -> None:
        api_views = {
            "profile": settings_profile_api,
            "emails": settings_emails_api,
            "keys": settings_keys_api,
            "socials": settings_socials_api,
            "password": settings_password_api,
            "agreement_sign": settings_agreement_sign_api,
            "email_validate": settings_email_validate_api,
        }
        for name, view in api_views.items():
            with self.subTest(endpoint=name):
                request = RequestFactory().get("/api/v1/settings/")
                request.user = self._auth_user("alice")

                response = view(request)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(_json(response), {"ok": False, "error": "Method not allowed."})

    def test_settings_detail_profile_populates_initial_values(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"]})

        fields = self._form_fields(self._settings_detail(fake_user)["profile"]["form"])

        self.assertEqual(fields["givenname"]["value"], "Alice")
        self.assertEqual(fields["sn"]["value"], "User")

    def test_settings_detail_profile_offers_locale_and_timezone_as_lists(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"]})

        fields = self._form_fields(self._settings_detail(fake_user)["profile"]["form"])

        for name, known in (("fasLocale", "en-US"), ("fasTimezone", "Europe/Zurich")):
            with self.subTest(name):
                self.assertEqual(fields[name]["widget"], "select")
                self.assertIn(known, [option["value"] for option in fields[name]["options"]])

    def test_settings_detail_offers_the_social_fields_in_their_own_section(self) -> None:
        fake_user = _fake_ipa_user(
            {"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"], "fasIRCNick": ["irc://alice"]}
        )

        payload = self._settings_detail(fake_user, "?tab=socials")

        self.assertEqual(payload["active_tab"], "socials")
        self.assertEqual(self._form_fields(payload["socials"]["form"])["fasIRCNick"]["value"], "irc://alice")
        self.assertIn("chat_defaults", payload["socials"])
        self.assertEqual(
            set(self._form_fields(payload["socials"]["form"])),
            {"fasIRCNick", "fasWebsiteUrl", "fasRssUrl", "fasGitHubUsername", "fasGitLabUsername"},
        )
        self.assertFalse(set(self._form_fields(payload["profile"]["form"])) & set(self._form_fields(payload["socials"]["form"])))
        self.assertNotIn("chat_defaults", payload["profile"])

    def test_settings_detail_privacy_accepts_boolean_fasisprivate(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                # Reproduces the real-world crash: value comes back as a bool.
                "fasIsPrivate": [True],
            }
        )

        fields = self._form_fields(self._settings_detail(fake_user, "?tab=privacy")["privacy"]["form"])

        self.assertTrue(fields["fasIsPrivate"]["checked"])

    def test_settings_detail_unavailable_freeipa_returns_json_error(self):
        cases = [
            (requests.exceptions.ConnectionError(), MSG_SERVICE_UNAVAILABLE),
            (None, "Unable to load your FreeIPA profile."),
        ]
        for outcome, error in cases:
            with self.subTest(error=error):
                request = RequestFactory().get(reverse("api-settings-detail"))
                request.user = self._auth_user("alice")
                side_effect = outcome if isinstance(outcome, Exception) else None
                with patch("core.freeipa.user.FreeIPAUser.get", return_value=outcome, side_effect=side_effect):
                    response = settings_detail_api(request)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(_json(response), {"ok": False, "error": error})

    @override_settings(SELF_SERVICE_ADDRESS_COUNTRY_ATTR="st")
    def test_settings_detail_profile_accepts_uppercase_country_attr(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"], "ST": ["US"]})

        fields = self._form_fields(self._settings_detail(fake_user)["profile"]["form"])

        self.assertEqual(fields["country_code"]["value"], "US")

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_profile_api_no_changes_short_circuits(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "c": ["US"],
                "fasLocale": ["en_US"],
                "fasTimezone": ["UTC"],
                "fasIsPrivate": ["FALSE"],
            }
        )
        request = self._api_post("/api/v1/settings/profile", _profile_data(fasLocale="en-US", fasTimezone="UTC"))

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True, "changed": False, "skipped_fields": []})
        mocked_update.assert_not_called()

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_profile_api_saves_changes(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "c": ["US"],
                "fasLocale": ["en_US"],
                "fasTimezone": ["UTC"],
            }
        )
        request = self._api_post(
            "/api/v1/settings/profile",
            _profile_data(givenname="Alicia", fasLocale="en-US", fasTimezone="UTC"),
        )

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True, return_value=([], True)) as mocked_update:
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True, "changed": True, "skipped_fields": []})
        self.assertEqual(mocked_update.call_count, 1)
        self.assertEqual(mocked_update.call_args.kwargs["direct_updates"].get("o_givenname"), "Alicia")

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_profile_api_reports_attributes_freeipa_refused_as_form_field_names(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"], "c": ["US"]})
        request = self._api_post(
            "/api/v1/settings/profile",
            _profile_data(country_code="CA", fasPronoun="they/them"),
        )

        with patch_freeipa_users(fake_user):
            with patch(
                "core.views_settings.profile._update_user_attrs",
                autospec=True,
                return_value=(["c", "faspronoun"], True),
            ):
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 200)
        payload = _json(response)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["changed"])
        self.assertCountEqual(payload["skipped_fields"], ["country_code", "fasPronoun"])

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_profile_api_update_connection_error_returns_unavailable(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "c": ["US"],
                "fasLocale": ["en_US"],
                "fasTimezone": ["UTC"],
                "fasIsPrivate": ["FALSE"],
            }
        )
        request = self._api_post(
            "/api/v1/settings/profile",
            _profile_data(givenname="Alicia", fasLocale="en-US", fasTimezone="UTC"),
        )

        with patch_freeipa_users(fake_user):
            with patch(
                "core.views_settings.profile._update_user_attrs",
                autospec=True,
                side_effect=requests.exceptions.ConnectionError(),
            ):
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(_json(response), {"ok": False, "error": MSG_SERVICE_UNAVAILABLE})

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_profile_api_load_connection_error_returns_unavailable(self):
        request = self._api_post("/api/v1/settings/profile", _profile_data(givenname="Alicia"))

        with patch("core.freeipa.user.FreeIPAUser.get", side_effect=requests.exceptions.ConnectionError()):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(_json(response), {"ok": False, "error": MSG_SERVICE_UNAVAILABLE})
        mocked_update.assert_not_called()

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_emails_api_update_connection_error_returns_unavailable(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "c": ["US"],
                "mail": ["a@example.org"],
                "fasRHBZEmail": ["rhbz@example.org"],
            }
        )
        # Reusing the verified Bugzilla address triggers a direct update (o_mail) rather than a pending validation.
        request = self._api_post(
            "/api/v1/settings/emails",
            {"mail": "rhbz@example.org", "fasRHBZEmail": "rhbz@example.org"},
        )

        with patch_freeipa_users(fake_user):
            with patch(
                "core.views_settings.profile._update_user_attrs",
                autospec=True,
                side_effect=requests.exceptions.ConnectionError(),
            ):
                response = settings_emails_api(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(_json(response), {"ok": False, "error": MSG_SERVICE_UNAVAILABLE})

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_keys_api_update_connection_error_returns_unavailable(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "c": ["US"],
                "fasGPGKeyId": ["0123456789ABCDEF"],
                "ipasshpubkey": [ssh_public_key("alice@example")],
            }
        )
        request = self._api_post(
            "/api/v1/settings/keys",
            {
                "fasGPGKeyId": "0123456789ABCDEF\nFEDCBA9876543210",
                "ipasshpubkey": ssh_public_key("alice@example"),
            },
        )

        with patch_freeipa_users(fake_user):
            with patch(
                "core.views_settings._helpers._update_user_attrs",
                autospec=True,
                side_effect=requests.exceptions.ConnectionError(),
            ):
                response = settings_keys_api(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(_json(response), {"ok": False, "error": MSG_SERVICE_UNAVAILABLE})

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_keys_api_saves_changes(self):
        fake_user = _fake_ipa_user(
            {
                "c": ["US"],
                "fasGPGKeyId": ["0123456789ABCDEF"],
                "ipasshpubkey": [ssh_public_key("alice@example")],
            }
        )
        request = self._api_post(
            "/api/v1/settings/keys",
            {
                "fasGPGKeyId": "0123456789ABCDEF\nFEDCBA9876543210",
                "ipasshpubkey": ssh_public_key("alice@example"),
            },
        )

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings._helpers._update_user_attrs", autospec=True, return_value=([], True)) as mocked_update:
                response = settings_keys_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True, "changed": True, "skipped_fields": []})
        self.assertEqual(mocked_update.call_count, 1)

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="fasstatusnote",
    )
    def test_settings_profile_api_submitted_country_satisfies_country_requirement(self):
        # No country on file: the country gate would block, but the submission itself sets one.
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "mail": ["a@example.org"],
            }
        )
        request = self._api_post("/api/v1/settings/profile", _profile_data(givenname="Alicia", country_code="US"))

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True, return_value=([], True)) as mocked_update:
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True, "changed": True, "skipped_fields": []})
        self.assertEqual(mocked_update.call_count, 1)
        kwargs = mocked_update.call_args.kwargs
        self.assertEqual(kwargs["direct_updates"].get("o_givenname"), "Alicia")
        self.assertIn("fasstatusnote=US", kwargs["setattrs"])

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="st",
    )
    def test_settings_profile_country_uses_direct_attr_update_for_st(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"], "st": ["CH"]})
        request = self._api_post("/api/v1/settings/profile", _profile_data(country_code="US"))

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
                mocked_update.return_value = ([], True)
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True, "changed": True, "skipped_fields": []})

        kwargs = mocked_update.call_args.kwargs
        direct_updates = kwargs.get("direct_updates", {})
        setattrs = kwargs.get("setattrs", [])
        self.assertEqual(direct_updates.get("o_st"), "US")
        self.assertNotIn("st=US", setattrs)

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="fasstatusnote",
    )
    def test_settings_profile_api_accepts_bcp47_locale_from_freeipa(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                # FreeIPA returns BCP47-ish form.
                "fasLocale": ["en-US"],
                "fasTimezone": ["Australia/Brisbane"],
                "fasstatusnote": [""],
            }
        )
        request = self._api_post(
            "/api/v1/settings/profile",
            _profile_data(country_code="CH", fasLocale="en-US", fasTimezone="Australia/Brisbane"),
        )

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
                mocked_update.return_value = ([], True)
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True, "changed": True, "skipped_fields": []})
        self.assertEqual(mocked_update.call_count, 1)
        setattrs = mocked_update.call_args.kwargs["setattrs"]
        self.assertIn("fasstatusnote=CH", setattrs)
        self.assertFalse(any(item.startswith("fasLocale") for item in setattrs))

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_profile_api_logs_invalid_profile_field_errors(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"], "c": ["US"]})
        request = self._api_post("/api/v1/settings/profile", _profile_data(fasTimezone="Not/AZone"))

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
                with self.assertLogs("core.views_settings", level="WARNING") as log_ctx:
                    response = settings_profile_api(request)

        self.assertEqual(response.status_code, 400)
        payload = _json(response)
        self.assertFalse(payload["ok"])
        self.assertIn("fasTimezone", payload["errors"])
        mocked_update.assert_not_called()
        self.assertTrue(any("Profile form validation failed" in line for line in log_ctx.output))
        self.assertTrue(any("fasTimezone" in line for line in log_ctx.output))
        self.assertTrue(any("Not/AZone" in line for line in log_ctx.output))

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_emails_api_logs_invalid_field_values(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "c": ["US"],
                "mail": ["alice@example.org"],
                "fasRHBZEmail": [""],
            }
        )
        request = self._api_post("/api/v1/settings/emails", {"mail": "not-an-email", "fasRHBZEmail": ""})

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
                with self.assertLogs("core.views_settings", level="WARNING") as log_ctx:
                    response = settings_emails_api(request)

        self.assertEqual(response.status_code, 400)
        payload = _json(response)
        self.assertFalse(payload["ok"])
        self.assertIn("mail", payload["errors"])
        mocked_update.assert_not_called()
        self.assertTrue(any("Emails form validation failed" in line for line in log_ctx.output))
        self.assertTrue(any("not-an-email" in line for line in log_ctx.output))

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_keys_api_logs_the_invalid_field_but_not_what_was_typed(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "c": ["US"],
                "fasGPGKeyId": ["0123456789ABCDEF"],
                "ipasshpubkey": [ssh_public_key("alice@example")],
            }
        )
        request = self._api_post(
            "/api/v1/settings/keys",
            {"fasGPGKeyId": "short", "ipasshpubkey": ssh_public_key("alice@example")},
        )

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings._helpers._update_user_attrs", autospec=True) as mocked_update:
                with self.assertLogs("core.views_settings", level="WARNING") as log_ctx:
                    response = settings_keys_api(request)

        self.assertEqual(response.status_code, 400)
        payload = _json(response)
        self.assertFalse(payload["ok"])
        self.assertIn("fasGPGKeyId", payload["errors"])
        mocked_update.assert_not_called()
        self.assertTrue(any("Keys form validation failed" in line for line in log_ctx.output))
        self.assertTrue(any("fasGPGKeyId" in line for line in log_ctx.output))
        self.assertFalse(any("short" in line for line in log_ctx.output))

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="c",
    )
    def test_settings_profile_api_saves_country_even_when_another_profile_field_is_invalid(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "c": ["US"],
                "fasTimezone": ["UTC"],
            }
        )
        request = self._api_post(
            "/api/v1/settings/profile",
            _profile_data(country_code="CA", fasTimezone="Not/AZone"),
        )

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True, return_value=([], True)) as mocked_update:
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 400)
        payload = _json(response)
        self.assertFalse(payload["ok"])
        self.assertIn("fasTimezone", payload["errors"])
        self.assertEqual(payload["errors"]["__all__"], [_COUNTRY_SAVED_WARNING])
        self.assertEqual(mocked_update.call_count, 1)
        self.assertEqual(mocked_update.call_args.kwargs.get("direct_updates"), {"o_c": "CA"})

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        SELF_SERVICE_ADDRESS_COUNTRY_ATTR="fasstatusnote",
    )
    def test_settings_profile_api_changes_blocked_without_country_code(self):
        fake_user = _fake_ipa_user(
            {
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "fasLocale": ["en_US"],
                "fasTimezone": ["UTC"],
                "fasIsPrivate": ["FALSE"],
                # Missing fasstatusnote -> no country code on file.
            }
        )
        data = _profile_data(givenname="Alicia", fasLocale="en-US", fasTimezone="UTC")
        del data["country_code"]
        request = self._api_post("/api/v1/settings/profile", data)

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
                response = settings_profile_api(request)

        self.assertEqual(response.status_code, 400)
        payload = _json(response)
        self.assertFalse(payload["ok"])
        self.assertIn("country_code", payload["errors"])
        mocked_update.assert_not_called()

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
    )
    def test_settings_emails_api_no_changes_short_circuits(self):
        fake_user = _fake_ipa_user({"mail": ["a@example.org"], "fasRHBZEmail": ["a@example.org"]})
        request = self._api_post(
            "/api/v1/settings/emails",
            {"mail": "a@example.org", "fasRHBZEmail": "a@example.org"},
        )

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.profile._update_user_attrs", autospec=True) as mocked_update:
                with patch("core.views_settings.profile._send_email_validation_email", autospec=True) as mocked_send:
                    response = settings_emails_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            _json(response),
            {"ok": True, "changed": False, "skipped_fields": [], "validation_sent": False},
        )
        mocked_update.assert_not_called()
        mocked_send.assert_not_called()

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
    )
    def test_settings_email_validate_detail_connection_error_returns_unavailable_message(self):
        factory = RequestFactory()
        request = factory.get(reverse("api-settings-email-validate-detail"), data={"token": "token"})
        request.user = self._auth_user("alice")

        with patch(
            "core.views_settings.email_validation.read_settings_email_validation_token",
            autospec=True,
            return_value={"u": "alice", "a": "mail", "v": "new@example.org"},
        ):
            with patch("core.freeipa.user.FreeIPAUser.get", side_effect=requests.exceptions.ConnectionError()):
                response = settings_email_validate_detail_api(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(_json(response), {"ok": False, "error": MSG_SERVICE_UNAVAILABLE})

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
    )
    def test_settings_email_validate_api_connection_error_returns_unavailable(self):
        request = self._api_post("/api/v1/settings/emails/validate", {"token": "token"})
        fake_user = _fake_ipa_user({"mail": ["a@example.org"]})

        with patch(
            "core.views_settings.email_validation.read_settings_email_validation_token",
            autospec=True,
            return_value={"u": "alice", "a": "mail", "v": "new@example.org"},
        ):
            with patch_freeipa_users(fake_user):
                with patch(
                    "core.views_settings.email_validation._update_user_attrs",
                    autospec=True,
                    side_effect=requests.exceptions.ConnectionError(),
                ):
                    response = settings_email_validate_api(request)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(_json(response), {"ok": False, "error": MSG_SERVICE_UNAVAILABLE})

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
    )
    def test_settings_keys_api_no_changes_short_circuits(self):
        fake_user = _fake_ipa_user(
            {
                "fasGPGKeyId": ["0123456789ABCDEF"],
                "ipasshpubkey": [ssh_public_key("alice@example")],
            }
        )
        request = self._api_post(
            "/api/v1/settings/keys",
            {"fasGPGKeyId": "0123456789ABCDEF", "ipasshpubkey": ssh_public_key("alice@example")},
        )

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings._helpers._update_user_attrs", autospec=True) as mocked_update:
                response = settings_keys_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True, "changed": False, "skipped_fields": []})
        mocked_update.assert_not_called()

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
    def test_password_change_keeps_this_session_and_ends_other_sessions(self) -> None:
        store = {"krbLastPwdChange": ["20260101000000Z"], "fasstatusnote": ["US"]}
        current = Client()
        other = Client()
        login_as_freeipa(current, "alice", fingerprint="20260101000000Z")
        login_as_freeipa(other, "alice", fingerprint="20260101000000Z")

        def _change_password(*_args, **_kwargs) -> None:
            store["krbLastPwdChange"] = ["20260201000000Z"]
            cache.delete(_user_cache_key("alice"))

        def _get_alice(username: str, **_kwargs) -> FreeIPAUser:
            return FreeIPAUser(username, {"uid": [username], **store})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_alice),
            patch("core.views_settings.password.build_freeipa_client") as mocked_build,
        ):
            mocked_build.return_value.change_password.side_effect = _change_password
            response = current.post(
                "/api/v1/settings/password",
                {"current_password": "oldpw", "new_password": "newpw", "confirm_new_password": "newpw"},
            )
            current_after = current.get("/api/v1/settings/detail", HTTP_ACCEPT="application/json")
            other_after = other.get("/api/v1/settings/detail", HTTP_ACCEPT="application/json")

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(current_after.status_code, 403)
        self.assertEqual(other_after.status_code, 403)

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
    def test_settings_password_api_reports_an_outage_as_503_without_an_error_event(self):
        # An ERROR record becomes a Sentry event carrying the traceback of every attempt.
        request = self._api_post(
            "/api/v1/settings/password",
            {"current_password": "oldpw", "new_password": "newpw", "confirm_new_password": "newpw"},
        )
        with (
            patch_freeipa_users(FreeIPAUser("alice", {"uid": ["alice"], "fasstatusnote": ["US"]})),
            patch("core.views_settings.password.build_freeipa_client", autospec=True) as mocked_build,
            self.assertNoLogs("core.views_settings.password", level="ERROR"),
        ):
            mocked_build.return_value.change_password.side_effect = requests.Timeout("timed out")
            response = settings_password_api(request)

        self.assertEqual(response.status_code, 503)

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False)
    def test_settings_password_api_rejects_weak_passwords_before_calling_freeipa(self):
        fake_user = SimpleNamespace(username="alice", email="alice@example.com", _user_data={"fasstatusnote": ["US"]})
        for weak in ("password", "12345678", "alice123"):
            with self.subTest(password=weak):
                request = self._api_post(
                    "/api/v1/settings/password",
                    {"current_password": "oldpw", "new_password": weak, "confirm_new_password": weak},
                )
                with (
                    patch_freeipa_users(FreeIPAUser("alice", {"uid": ["alice"], **fake_user._user_data})),
                    patch("core.views_settings.password.build_freeipa_client", autospec=True) as mocked_build,
                ):
                    response = settings_password_api(request)

                self.assertEqual(response.status_code, 400)
                self.assertIn("new_password", _json(response)["errors"])
                mocked_build.return_value.change_password.assert_not_called()

    @override_settings(FREEIPA_HOST="ipa.test", FREEIPA_VERIFY_SSL=False, AUTH_RATE_LIMIT_LOGIN_LIMIT=3)
    def test_settings_password_api_shares_the_login_password_guess_budget(self):
        # A stolen session must not get unlimited guesses at the current password, and the guesses
        # count against the same bucket as anonymous logins for the account.
        cache.clear()
        fake_user = SimpleNamespace(username="alice", _user_data={"fasstatusnote": ["US"]})
        data = {"current_password": "guess", "new_password": "newpw", "confirm_new_password": "newpw"}

        with (
            patch_freeipa_users(fake_user),
            patch("core.views_settings.password.build_freeipa_client", autospec=True) as mocked_build,
        ):
            mocked_build.return_value.change_password.side_effect = exceptions.PWChangeInvalidPassword("bad", 400)
            allow_request(scope="auth.login", key_parts=["127.0.0.1", "alice"], limit=3, window_seconds=300)
            statuses = [
                settings_password_api(self._api_post("/api/v1/settings/password", data)).status_code
                for _ in range(3)
            ]

        self.assertEqual(statuses, [400, 400, 429])
        self.assertEqual(mocked_build.return_value.change_password.call_count, 2)

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
    )
    def test_settings_password_api_includes_otp_when_provided(self):
        request = self._api_post(
            "/api/v1/settings/password",
            {
                "current_password": "oldpw",
                "otp": "123456",
                "new_password": "newpw",
                "confirm_new_password": "newpw",
            },
        )
        fake_user = SimpleNamespace(username="alice", _user_data={"fasstatusnote": ["US"]})

        with (
            patch_freeipa_users(FreeIPAUser("alice", {"uid": ["alice"], **fake_user._user_data})),
        ):
            with patch("core.views_settings.password.build_freeipa_client", autospec=True) as mocked_build:
                mocked_client = mocked_build.return_value
                mocked_client.change_password.return_value = None

                response = settings_password_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True})
        mocked_client.change_password.assert_called_once_with("alice", "newpw", "oldpw", otp="123456")

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
    )
    def test_settings_password_api_invalid_form_returns_field_errors(self):
        request = self._api_post(
            "/api/v1/settings/password",
            {"current_password": "oldpw", "new_password": "newpw", "confirm_new_password": "different"},
        )
        fake_user = SimpleNamespace(username="alice", _user_data={"fasstatusnote": ["US"]})

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.password.build_freeipa_client", autospec=True) as mocked_build:
                response = settings_password_api(request)

        self.assertEqual(response.status_code, 400)
        payload = _json(response)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["errors"])
        mocked_build.return_value.change_password.assert_not_called()

    @override_settings(
        DEBUG=True,
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
    )
    def test_settings_password_api_wrong_current_password_returns_non_debug_error(self):
        request = self._api_post(
            "/api/v1/settings/password",
            {"current_password": "wrongpw", "new_password": "newpw", "confirm_new_password": "newpw"},
        )
        fake_user = SimpleNamespace(username="alice", _user_data={"fasstatusnote": ["US"]})
        invalid_password_error = exceptions.PWChangeInvalidPassword("bad")

        with (
            patch_freeipa_users(fake_user),
            patch("core.views_settings.password.build_freeipa_client", autospec=True) as mocked_build,
            patch("core.views_settings.password.logger.info") as info_mock,
        ):
            mocked_client = mocked_build.return_value
            mocked_client.change_password.side_effect = invalid_password_error

            response = settings_password_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(_json(response), {"ok": False, "error": "Incorrect current password or OTP."})
        info_mock.assert_called_once_with(
            "Password change rejected (invalid current password/OTP) username=%s error=%s",
            "alice",
            invalid_password_error,
        )

    @override_settings(
        DEBUG=True,
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
    )
    def test_settings_password_api_unauthorized_logs_exception_object_for_observability(self):
        request = self._api_post(
            "/api/v1/settings/password",
            {"current_password": "wrongpw", "new_password": "newpw", "confirm_new_password": "newpw"},
        )
        fake_user = SimpleNamespace(username="alice", _user_data={"fasstatusnote": ["US"]})
        auth_error = exceptions.Unauthorized("bad credentials")

        with (
            patch_freeipa_users(fake_user),
            patch("core.views_settings.password.build_freeipa_client", autospec=True) as mocked_build,
            patch("core.views_settings.password.logger.info") as info_mock,
        ):
            mocked_client = mocked_build.return_value
            mocked_client.change_password.side_effect = auth_error

            response = settings_password_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(_json(response), {"ok": False, "error": "Incorrect current password or OTP."})
        info_mock.assert_called_once_with(
            "Password change rejected (bad credentials) username=%s error=%s",
            "alice",
            auth_error,
        )

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
    )
    def test_settings_password_api_policy_rejection_returns_error(self):
        request = self._api_post(
            "/api/v1/settings/password",
            {"current_password": "oldpw", "new_password": "weak", "confirm_new_password": "weak"},
        )
        fake_user = SimpleNamespace(username="alice", _user_data={"fasstatusnote": ["US"]})

        with (
            patch_freeipa_users(fake_user),
            patch("core.views_settings.password.build_freeipa_client", autospec=True) as mocked_build,
        ):
            mocked_build.return_value.change_password.side_effect = exceptions.PWChangePolicyError("too weak")

            response = settings_password_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            _json(response),
            {"ok": False, "error": "Password change rejected by policy. Please choose a stronger password."},
        )

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
    )
    def test_settings_agreement_sign_api_signs_agreement(self):
        request = self._api_post("/api/v1/settings/agreements/sign", {"cn": "coc"})
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"]})
        signed_by: list[str] = []
        agreement = SimpleNamespace(
            cn="coc", description="", groups=[], enabled=True, users=[], add_user=signed_by.append
        )

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.agreements.has_enabled_agreements", return_value=True):
                with patch("core.freeipa.agreement.FreeIPAFASAgreement.all", autospec=True, return_value=[agreement]):
                    with patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True, return_value=agreement):
                        response = settings_agreement_sign_api(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_json(response), {"ok": True, "already_signed": False})
        self.assertEqual(signed_by, ["alice"])

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
    )
    def test_settings_agreement_sign_api_without_cn_is_rejected(self):
        request = self._api_post("/api/v1/settings/agreements/sign", {"cn": ""})
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"]})

        with patch_freeipa_users(fake_user):
            with patch("core.views_settings.agreements.has_enabled_agreements", return_value=True):
                with patch("core.freeipa.agreement.FreeIPAFASAgreement.get", autospec=True) as mocked_get:
                    response = settings_agreement_sign_api(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(_json(response), {"ok": False, "error": "Agreement not found."})
        mocked_get.assert_not_called()

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
    )
    def test_settings_detail_only_passes_through_known_highlights(self):
        fake_user = _fake_ipa_user({"givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"]})
        cases = [
            ("?tab=profile&highlight=country_code", "country_code"),
            ("?tab=profile&highlight=not_a_real_field", ""),
            ("?tab=profile", ""),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                payload = self._settings_detail(fake_user, query)
                self.assertEqual(payload["profile"]["highlight"], expected)

    def test_single_keys_stored_as_plain_text_are_listed_whole(self) -> None:
        key = "ssh-ed25519 AAAAC3Nza alice@example"
        fake_user = _fake_ipa_user({"fasGPGKeyId": "0123456789ABCDEF", "ipasshpubkey": key})

        fields = self._settings_detail(fake_user, "?tab=keys")["keys"]["form"]["fields"]

        # Splitting the text into characters here would be saved back over the keys.
        self.assertEqual(
            {field["name"]: field["value"] for field in fields},
            {"fasGPGKeyId": "0123456789ABCDEF", "ipasshpubkey": key},
        )


@override_settings(SELF_SERVICE_ADDRESS_COUNTRY_ATTR="fasstatusnote")
class SettingsRefusalTests(TestCase):
    """Saves that must change nothing: FreeIPA unusable, country missing, budget spent, bad input."""

    _PASSWORD = {"current_password": "oldpw", "new_password": "newpw", "confirm_new_password": "newpw"}

    def setUp(self) -> None:
        cache.clear()
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))
        login_as_freeipa(self.client, "alice")
        self.update = self.enterContext(
            patch("core.views_settings.profile._update_user_attrs", autospec=True, return_value=([], True))
        )
        self.password_client = self.enterContext(
            patch("core.views_settings.password.build_freeipa_client", autospec=True)
        ).return_value

    def _patch_alice(self, **attrs: str) -> None:
        data = {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "cn": ["Alice User"], "mail": ["a@x.org"]}
        data |= {name: [value] for name, value in attrs.items()}
        users = patch_freeipa_users(FreeIPAUser("alice", {name: value for name, value in data.items() if value != [""]}))
        users.start()
        self.addCleanup(users.stop)

    def _post(self, route: str, data: dict[str, str]) -> HttpResponse:
        return self.client.post(reverse(route), data)

    def test_a_rejected_profile_is_not_partly_saved_through_the_country_fallback(self) -> None:
        self._patch_alice(fasstatusnote="US", sn="")
        unchanged = {"givenname": "Alice", "sn": "", "country_code": "CH", "fasTimezone": "Not/AZone"}
        for label, changes in (
            ("first name changed", {"givenname": "Alicia", "sn": ""}),
            ("surname changed", {"sn": "Changed"}),
            ("unknown country", {"country_code": "XX"}),
            ("required field still empty", {}),
        ):
            with self.subTest(label):
                response = self._post("api-settings-profile", _profile_data(**(unchanged | changes)))

                self.assertEqual(response.status_code, 400)
                self.assertNotIn(_COUNTRY_SAVED_WARNING, _json(response)["errors"].get("__all__", []))
                self.update.assert_not_called()

    def test_email_and_password_changes_wait_for_a_country(self) -> None:
        self._patch_alice()
        for route, data in (
            ("api-settings-emails", {"mail": "new@x.org", "fasRHBZEmail": ""}),
            ("api-settings-password", self._PASSWORD),
        ):
            with self.subTest(route):
                response = self._post(route, data)

                self.assertEqual(response.status_code, 400)
                self.assertIn("Tell us which country you live in", _json(response)["error"])
        self.assertEqual(list(Email.objects.all()), [])
        self.password_client.change_password.assert_not_called()

    @override_settings(AUTH_RATE_LIMIT_SETTINGS_FREEIPA_WRITE_LIMIT=1)
    def test_profile_and_email_writes_stop_when_the_write_budget_is_spent(self) -> None:
        # Making the verified Bugzilla address primary is written at once, without a validation mail.
        self._patch_alice(fasstatusnote="US", fasRHBZEmail="bz@x.org")
        for route, data in (
            ("api-settings-profile", _profile_data(givenname="Alicia")),
            ("api-settings-emails", {"mail": "bz@x.org", "fasRHBZEmail": "bz@x.org"}),
        ):
            with self.subTest(route):
                cache.clear()
                RateLimitCounter.objects.all().delete()
                self.update.reset_mock()

                statuses = [self._post(route, data).status_code for _ in range(2)]

                self.assertEqual(statuses, [200, 429])
                self.update.assert_called_once()

    def test_nothing_is_read_or_written_while_freeipa_is_marked_unavailable(self) -> None:
        self._patch_alice(fasstatusnote="US")
        with patch("core.views_settings._helpers.freeipa_breaker.is_open", return_value=True):
            response = self._post("api-settings-profile", _profile_data(givenname="Alicia"))

        self.assertEqual(response.status_code, 503)
        self.update.assert_not_called()

    def test_a_failed_password_change_announces_nothing(self) -> None:
        self._patch_alice(fasstatusnote="US")
        for error, status in (
            (exceptions.PasswordExpired("expired"), 400),
            (exceptions.FreeIPAError("ldap secret detail"), 502),
            (RuntimeError("ldap secret detail"), 500),
        ):
            with self.subTest(error=type(error).__name__):
                RateLimitCounter.objects.all().delete()
                self.password_client.change_password.side_effect = error

                response = self._post("api-settings-password", self._PASSWORD)

                self.assertEqual(response.status_code, status)
                self.assertFalse(_json(response)["ok"])
                self.assertNotIn(b"secret detail", response.content)
                self.assertEqual(list(Email.objects.all()), [])
