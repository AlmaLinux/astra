from __future__ import annotations

from typing import override
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.models import MembershipLog, MembershipRequest
from core.tests.utils_test_data import ensure_membership_type, login_as_freeipa, patch_freeipa_users


class SettingsShellApiTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        # The settings payload asks FreeIPA for the OTP tokens and the password policy; neither is under test here.
        self.otp_tokens = self.enterContext(
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[])
        )
        self.enterContext(patch("core.forms_security.password_min_length", autospec=True, return_value=None))

    def _fake_user(self) -> FreeIPAUser:
        return FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "cn": ["Alice User"],
                "mail": ["alice@example.org"],
                "fasstatusnote": ["US"],
            },
        )

    def test_settings_page_bootstrap_uses_canonical_detail_endpoint(self) -> None:
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(self._fake_user()),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
        ):
            page_response = self.client.get(f'{reverse("settings")}?tab=security')
            api_response = self.client.get(f'{reverse("api-settings-detail")}?tab=security')

        self.assertEqual(page_response.status_code, 200)
        self.assertContains(page_response, 'data-settings-root=""')
        self.assertContains(page_response, f'data-settings-api-url="{reverse("api-settings-detail")}"')
        self.assertNotContains(page_response, 'id="id_current_password"')
        # Every settings form submits to an /api/v1/ endpoint, never back to a page route.
        route_config = page_response.context["settings_route_config"]
        self.assertEqual(route_config["profile_submit_url"], reverse("api-settings-profile"))
        self.assertEqual(route_config["emails_submit_url"], reverse("api-settings-emails"))
        self.assertEqual(route_config["keys_submit_url"], reverse("api-settings-keys"))
        self.assertEqual(route_config["socials_submit_url"], reverse("api-settings-socials"))
        self.assertEqual(route_config["socials_url"], f'{reverse("settings")}?tab=socials')
        self.assertEqual(route_config["password_submit_url"], reverse("api-settings-password"))
        self.assertEqual(route_config["privacy_submit_url"], reverse("api-settings-privacy"))
        self.assertEqual(route_config["agreement_sign_url"], reverse("api-settings-agreement-sign"))
        self.assertEqual(route_config["otp_add_url"], reverse("api-settings-otp-add"))
        self.assertEqual(route_config["otp_confirm_url"], reverse("api-settings-otp-confirm"))
        self.assertEqual(route_config["otp_enable_url"], reverse("api-settings-otp-enable"))
        self.assertEqual(route_config["otp_disable_url"], reverse("api-settings-otp-disable"))
        self.assertEqual(route_config["otp_delete_url"], reverse("api-settings-otp-delete"))
        self.assertEqual(route_config["otp_rename_url"], reverse("api-settings-otp-rename"))
        self.assertEqual(route_config["avatar_upload_url"], reverse("api-settings-avatar-upload"))
        self.assertEqual(route_config["avatar_delete_url"], reverse("api-settings-avatar-delete"))
        self.assertEqual(
            route_config["account_deletion_submit_url"],
            reverse("api-settings-account-deletion-request"),
        )
        self.assertEqual(
            route_config["account_deletion_cancel_url"],
            reverse("api-settings-account-deletion-cancel"),
        )
        self.assertEqual(
            route_config["membership_terminate_url_template"],
            reverse("api-settings-membership-terminate", kwargs={"membership_type_code": "__membership_type_code__"}),
        )

        self.assertEqual(api_response.status_code, 200)
        payload = api_response.json()
        self.assertEqual(payload["active_tab"], "security")
        self.assertEqual(payload["tabs"], ["profile", "emails", "socials", "keys", "security", "privacy", "membership"])
        self.assertIn("password", payload["security"])
        # The new token's secret/URI/QR come back from the OTP add API, not the detail payload.
        self.assertEqual(set(payload["security"]["otp_confirm"]), {"form"})
        self.assertNotIn("submit_url", payload)
        self.assertNotIn("settings_url", payload)
        self.assertNotIn("tab_labels", payload)
        self.assertEqual(api_response["Cache-Control"], "private, no-cache")

    @override_settings(SETTINGS_VIEW_RATE_LIMIT_LIMIT=2)
    def test_settings_detail_api_limits_each_user_before_asking_freeipa(self) -> None:
        url = f'{reverse("api-settings-detail")}?tab=security'
        bob = FreeIPAUser("bob", {"uid": ["bob"], "fasstatusnote": ["US"]})

        with (
            patch_freeipa_users(self._fake_user(), bob),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
            self.assertLogs("core.rate_limit", "WARNING") as denials,
        ):
            login_as_freeipa(self.client, "alice")
            statuses = [self.client.get(url).status_code for _ in range(3)]
            lookups = self.otp_tokens.call_count
            login_as_freeipa(self.client, "bob")
            other_user_status = self.client.get(url).status_code

        self.assertEqual(statuses, [200, 200, 429])
        self.assertEqual(lookups, 2)
        self.assertEqual(other_user_status, 200)
        # Alerts are built on this event.
        self.assertEqual(
            [(record.event, record.endpoint) for record in denials.records if record.event.endswith(".denied")],
            [("astra.security.rate_limit.denied", "api-settings-detail")],
        )

    def test_settings_fields_have_one_id_each(self) -> None:
        # The page holds every section and dialog at once, so a shared id would leave a label on the wrong control.
        login_as_freeipa(self.client, "alice")
        self.otp_tokens.return_value = [{"ipatokenuniqueid": ["token-1"], "description": ["Phone"]}]

        with (
            patch_freeipa_users(self._fake_user()),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
        ):
            payload = self.client.get(f'{reverse("api-settings-detail")}?tab=security').json()

        def field_ids(node: object) -> list[str]:
            if isinstance(node, dict):
                if "widget" in node:
                    return [node["id"]] if node["widget"] != "hidden" else []
                return [found for value in node.values() for found in field_ids(value)]
            if isinstance(node, list):
                return [found for value in node for found in field_ids(value)]
            return []

        ids = field_ids(payload)
        self.assertEqual(sorted(ids), sorted(set(ids)))

    def test_settings_profile_select_value_is_the_selected_option(self) -> None:
        # The Vue page preselects the option whose value equals field.value, so it must be a string.
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(self._fake_user()),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=profile')

        self.assertEqual(response.status_code, 200)
        fields = {field["name"]: field for field in response.json()["profile"]["form"]["fields"]}
        self.assertEqual(fields["country_code"]["widget"], "select")
        self.assertEqual(fields["country_code"]["value"], "US")

    def test_settings_profile_avatar_provider_is_a_code_without_urls(self) -> None:
        login_as_freeipa(self.client, "alice")
        cases = [
            (("avatar.providers.LibRAvatarProvider", "avatar.providers.GravatarAvatarProvider"), "libravatar"),
            (("avatar.providers.GravatarAvatarProvider", "avatar.providers.DefaultAvatarProvider"), "gravatar"),
        ]

        for providers, expected_code in cases:
            with (
                self.subTest(providers=providers),
                override_settings(AVATAR_PROVIDERS=providers),
                patch_freeipa_users(self._fake_user()),
                patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
            ):
                response = self.client.get(f'{reverse("api-settings-detail")}?tab=profile')

            self.assertEqual(response.status_code, 200)
            profile = response.json()["profile"]
            self.assertEqual(profile["avatar_provider"], expected_code)
            self.assertIs(profile["avatar_is_private"], False)
            self.assertNotIn("avatar_manage_url", profile)
            self.assertNotIn("avatar_is_local", profile)

    def test_settings_profile_flags_private_users_so_the_vue_hides_the_provider_link(self) -> None:
        # A private user's identicon is forced by username, so a photo uploaded at the provider would never show.
        login_as_freeipa(self.client, "alice")
        fake_user = self._fake_user()
        fake_user._user_data["fasIsPrivate"] = ["TRUE"]

        with (
            override_settings(AVATAR_PROVIDERS=("core.avatar_providers.PublicUsersGravatarAvatarProvider",)),
            patch_freeipa_users(fake_user),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=profile')

        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["profile"]["avatar_is_private"], True)

    def test_settings_detail_api_rejects_non_get(self) -> None:
        login_as_freeipa(self.client, "alice")

        with patch_freeipa_users(self._fake_user()):
            response = self.client.post(reverse("api-settings-detail"))

        self.assertEqual(response.status_code, 405)
        self.assertJSONEqual(response.content, {"ok": False, "error": "Method not allowed."})
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_settings_detail_api_builds_json_without_rendering_shell(self) -> None:
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(self._fake_user()),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
            patch("core.views_settings.shell.render", autospec=True, side_effect=AssertionError("render should not be called")),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=security')

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["active_tab"], "security")
        self.assertIn("security", payload)
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_settings_detail_security_lists_otp_tokens_from_a_single_lookup(self) -> None:
        login_as_freeipa(self.client, "alice")
        raw_tokens = [
            {"ipatokenuniqueid": ["tok-b"], "description": ["Phone"], "ipatokendisabled": [False]},
            {"ipatokenuniqueid": ["tok-a"], "description": ["laptop"], "ipatokendisabled": ["TRUE"]},
            {"ipatokenuniqueid": ["tok-c"]},
        ]

        self.otp_tokens.return_value = raw_tokens

        with (
            patch_freeipa_users(self._fake_user()),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=security')

        self.assertEqual(response.status_code, 200)
        security = response.json()["security"]
        self.assertTrue(security["using_otp"])
        # Sorted by name; FreeIPA's list-wrapped booleans are parsed, not truth-tested.
        self.assertEqual(
            security["otp_tokens"],
            [
                {"description": "", "unique_id": "tok-c", "disabled": False},
                {"description": "laptop", "unique_id": "tok-a", "disabled": True},
                {"description": "Phone", "unique_id": "tok-b", "disabled": False},
            ],
        )
        self.otp_tokens.assert_called_once_with("alice")

    def test_settings_detail_security_survives_otp_lookup_failure(self) -> None:
        login_as_freeipa(self.client, "alice")
        self.otp_tokens.side_effect = RuntimeError("otp api down")

        with (
            patch_freeipa_users(self._fake_user()),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
            self.assertLogs("core.views_settings", "WARNING"),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=security')

        self.assertEqual(response.status_code, 200)
        security = response.json()["security"]
        self.assertFalse(security["using_otp"])
        self.assertEqual(security["otp_tokens"], [])

    def test_settings_detail_survives_agreement_listing_failure_and_logs_it(self) -> None:
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(self._fake_user()),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.views_settings.shell.list_agreements_for_user", autospec=True, side_effect=RuntimeError("down")),
            self.assertLogs("core.views_settings", "WARNING"),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=profile')

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("agreements", response.json())

    def test_settings_detail_unknown_agreement_returns_json_404(self) -> None:
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(self._fake_user()),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=True),
            patch("core.views_settings.shell.list_agreements_for_user", autospec=True, return_value=[]),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=agreements&agreement=missing')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"ok": False, "error": "Agreement not found."})

    def test_settings_pages_have_the_page_header_with_a_way_back_to_the_profile(self) -> None:
        login_as_freeipa(self.client, "alice")
        profile_url = reverse("user-profile", kwargs={"username": "alice"})

        with patch_freeipa_users(self._fake_user()):
            pages = [self.client.get(reverse("settings")), self.client.get(reverse("settings-email-validate"))]

        for page in pages:
            with self.subTest(path=page.request["PATH_INFO"]):
                self.assertContains(page, '<h1 class="m-0">Settings</h1>', html=True)
                self.assertContains(
                    page,
                    f'<a class="btn btn-outline-secondary" href="{profile_url}">Back to my profile</a>',
                    html=True,
                )

    def test_settings_detail_api_says_who_the_settings_belong_to(self) -> None:
        login_as_freeipa(self.client, "alice")

        with (
            patch_freeipa_users(FreeIPAUser("alice", {"uid": ["alice"], "displayname": ["Alice Q. User"]})),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
        ):
            profile = self.client.get(reverse("api-settings-detail")).json()["profile"]

        self.assertEqual((profile["username"], profile["full_name"]), ("alice", "Alice Q. User"))

    def test_stored_locale_and_timezone_outside_the_lists_survive_saving_another_field(self) -> None:
        login_as_freeipa(self.client, "alice")
        user = self._fake_user()
        user._user_data["fasLocale"] = ["xx_QQ"]
        user._user_data["fasTimezone"] = ["Mars/Olympus"]

        with (
            patch_freeipa_users(user),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
            patch("core.ipa_user_attrs.FreeIPAUser.get_client", autospec=True) as get_client,
        ):
            payload = self.client.get(reverse("api-settings-detail")).json()
            fields = {field["name"]: field for field in payload["profile"]["form"]["fields"]}
            for name, stored in (("fasLocale", "xx-QQ"), ("fasTimezone", "Mars/Olympus")):
                with self.subTest(name):
                    self.assertEqual(fields[name]["widget"], "select")
                    self.assertEqual(fields[name]["value"], stored)
                    self.assertIn(stored, [option["value"] for option in fields[name]["options"]])

            # Post back exactly what the form holds, with one other field changed.
            data = {name: field["value"] for name, field in fields.items()}
            response = self.client.post(reverse("api-settings-profile"), data=data | {"givenname": "Robin"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["changed"])
        updates = get_client.return_value.user_mod.call_args.kwargs
        self.assertEqual(updates["o_givenname"], "Robin")
        written = str(updates).lower()
        self.assertNotIn("faslocale", written)
        self.assertNotIn("fastimezone", written)


class SettingsMembershipHistoryApiTests(TestCase):
    """The member's own history, which leaves out what only concerns the committee."""

    def _log(self, action: str, *, actor: str, membership_request: MembershipRequest | None = None) -> None:
        MembershipLog.objects.create(
            actor_username=actor,
            target_username="alice",
            membership_type_id="individual",
            action=action,
            membership_request=membership_request,
        )

    def test_history_hides_ignored_and_reopened_and_says_who_ended_a_membership(self) -> None:
        ensure_membership_type("individual")
        self._log(MembershipLog.Action.requested, actor="alice")
        self._log(MembershipLog.Action.ignored, actor="reviewer")
        self._log(MembershipLog.Action.reopened, actor="reviewer")
        self._log(MembershipLog.Action.terminated, actor="reviewer")
        self._log(MembershipLog.Action.terminated, actor="alice")
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "fasstatusnote": ["US"]})

        with (
            patch_freeipa_users(alice),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]),
            patch("core.forms_security.password_min_length", autospec=True, return_value=None),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=membership')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(entry["action"], entry["ended_by_member"]) for entry in response.json()["membership"]["history"]],
            [("terminated", True), ("terminated", False), ("requested", False)],
        )

    def test_history_says_which_entries_belong_to_a_request(self) -> None:
        ensure_membership_type("individual")
        # Added by hand or imported: there was no request.
        self._log(MembershipLog.Action.terminated, actor="reviewer")
        membership_request = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        self._log(MembershipLog.Action.requested, actor="alice", membership_request=membership_request)
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "fasstatusnote": ["US"]})

        with (
            patch_freeipa_users(alice),
            patch("core.views_settings.shell.has_enabled_agreements", autospec=True, return_value=False),
            patch("core.freeipa.user.FreeIPAUser.otp_tokens", autospec=True, return_value=[]),
            patch("core.forms_security.password_min_length", autospec=True, return_value=None),
        ):
            response = self.client.get(f'{reverse("api-settings-detail")}?tab=membership')

        self.assertEqual(
            [(entry["action"], entry["has_request"]) for entry in response.json()["membership"]["history"]],
            [("requested", True), ("terminated", False)],
        )
