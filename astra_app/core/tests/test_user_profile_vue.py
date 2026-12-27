import datetime
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.membership import MembershipPanelEntry
from core.models import Membership, MembershipRequest, MembershipType, Organization
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users


class UserProfileVueTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch_freeipa_users(make_freeipa_user("alice")))

    @override_settings(
        DJANGO_VITE={
            "default": {
                "dev_mode": True,
                "dev_server_protocol": "http",
                "dev_server_host": "localhost",
                "dev_server_port": 5173,
                "static_url_prefix": "",
            }
        },
    )
    def test_user_profile_page_renders_vue_controller_shell_contract(self) -> None:
        username = "alice"
        login_as_freeipa(self.client, username)

        with patch(
            "core.views_users._profile_context_for_user",
            side_effect=AssertionError("profile page route must not build server-rendered profile data"),
        ):
            response = self.client.get(f"/user/{username}/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-user-profile-root")
        self.assertContains(response, f'data-user-profile-api-url="/api/v1/users/{username}/profile/detail"')
        self.assertContains(response, 'data-user-profile-settings-profile-url="/settings/?tab=profile"')
        self.assertContains(response, 'data-user-profile-membership-history-url-template="/membership/log/?username=__username__"')
        self.assertContains(response, 'data-user-profile-membership-request-url="/membership/request/"')
        self.assertContains(
            response,
            'data-user-profile-membership-update-url-template="/api/v1/membership/__membership_id__/update"',
        )
        self.assertContains(
            response,
            'data-user-profile-membership-terminate-url-template="/api/v1/membership/__membership_id__/terminate"',
        )
        self.assertContains(
            response,
            f'data-user-profile-membership-notes-summary-url="{reverse("api-membership-notes-aggregate-summary")}?target_type=user&amp;target={username}"',
        )
        self.assertContains(
            response,
            f'data-user-profile-membership-notes-detail-url="{reverse("api-membership-notes-aggregate")}?target_type=user&amp;target={username}"',
        )
        self.assertContains(response, f'data-user-profile-membership-notes-add-url="{reverse("api-membership-notes-aggregate-add")}"')
        self.assertContains(response, 'data-user-profile-membership-notes-can-view="false"')
        self.assertContains(response, 'data-user-profile-membership-notes-can-write="false"')
        self.assertContains(response, 'data-user-profile-agreements-url-template="/settings/?tab=agreements&amp;agreement=__agreement_cn__"')
        self.assertContains(response, 'data-user-profile-agreement-detail-url-template="/agreements/__agreement_cn__/"')
        self.assertContains(response, 'data-user-profile-groups-url="/groups/"')
        self.assertContains(response, 'data-user-profile-chat-irc-default-server="irc.libera.chat"')
        self.assertContains(response, 'data-user-profile-chat-matrix-default-server="matrix.org"')
        self.assertContains(response, 'data-user-profile-chat-mattermost-default-server="chat.almalinux.org"')
        self.assertContains(response, 'data-user-profile-chat-mattermost-default-team="almalinux"')
        self.assertContains(response, 'data-user-profile-chat-matrix-to-args="web-instance[element.io]=app.element.io"')
        self.assertContains(response, 'src="http://localhost:5173/src/entrypoints/userProfile.ts"')

    def test_user_profile_detail_api_preserves_top_level_sections_and_avatar(self) -> None:
        username = "alice"
        login_as_freeipa(self.client, username)

        profile_user = FreeIPAUser(
            username,
            {
                "uid": [username],
                "givenname": ["Alice"],
                "sn": ["Example"],
                "mail": ["alice@example.test"],
                "timezone": ["UTC"],
                "fasIRCNick": ["aliceirc"],
            },
        )

        with (
            patch_freeipa_users(profile_user),
            patch("core.views_users._is_membership_committee_viewer", return_value=False),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch("core.views_users.resolve_avatar_urls_for_users", return_value=({username: "https://avatars.example/alice.png"}, 1, 0)),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": False,
                    "membership_can_add": False,
                    "membership_can_change": False,
                    "membership_can_delete": False,
                },
            ),
        ):
            response = self.client.get(reverse("api-user-profile-detail", args=[username]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["summary"]["username"], username)
        self.assertEqual(payload["summary"]["full_name"], "Alice Example")
        self.assertEqual(payload["summary"]["email"], "alice@example.test")
        self.assertEqual(payload["summary"]["avatar_url"], "https://avatars.example/alice.png")
        self.assertEqual(payload["groups"]["username"], username)
        self.assertEqual(payload["summary"]["social_profiles"], [])
        self.assertIn("membership", payload)
        self.assertEqual(payload["membership"]["entries"], [])
        self.assertEqual(payload["membership"]["pending_entries"], [])
        self.assertIn("account_setup", payload)

    def test_user_profile_detail_api_returns_data_only_payload(self) -> None:
        username = "alice"
        login_as_freeipa(self.client, username)

        membership_type = MembershipType(code="individual", name="Individual", description="Personal membership")

        context = {
            "fu": FreeIPAUser(
                username,
                {
                    "uid": [username],
                    "givenname": ["Alice"],
                    "sn": ["Example"],
                    "mail": ["alice@example.test"],
                    "timezone": ["UTC"],
                },
            ),
            "profile_email": "alice@example.test",
            "viewer_is_membership_committee": True,
            "country_code": "US",
            "pronouns": "she/her",
            "locale": "en_US",
            "timezone_name": "UTC",
            "irc_nicks": ["aliceirc"],
            "social_profile_urls": [
                {
                    "platform": "x",
                    "urls": ["https://x.com/alice"],
                }
            ],
            "website_url_values": ["https://example.com", "plain.example.test/path"],
            "rss_url_values": ["https://example.com/feed.xml"],
            "rhbz_email": "",
            "github_username": "alice",
            "gitlab_username": "",
            "gpg_keys": [],
            "ssh_keys": [],
            "is_self": True,
            "groups": [{"cn": "infra", "role": "sponsor"}],
            "agreements": ["Code of Conduct"],
            "missing_agreements": [{"cn": "FPCA", "required_by": ["infra"]}],
            "account_setup_required_actions": [{"id": "country-code-missing-alert"}],
            "account_setup_required_is_rfi": False,
            "account_setup_recommended_actions": [{"id": "membership-request-recommended-alert"}],
            "show_membership_card": True,
            "membership_can_request_any": True,
            "membership_entries": [
                MembershipPanelEntry(
                    membership=Membership(
                        pk=42,
                        target_username=username,
                        membership_type=membership_type,
                        created_at=datetime.datetime(2024, 1, 15, 12, tzinfo=datetime.UTC),
                        expires_at=datetime.datetime(2026, 4, 30, tzinfo=datetime.UTC),
                    ),
                    request_id=17,
                    is_expiring_soon=True,
                    has_pending_request_in_category=False,
                    can_request_tier_change=True,
                    tier_change_membership_type_code="platinum",
                )
            ],
            "membership_pending_requests": [
                MembershipRequest(
                    pk=23,
                    requested_organization=Organization(name="Acme Org"),
                    membership_type=membership_type,
                    status="on_hold",
                )
            ],
        }

        with (
            patch("core.views_users._profile_context_for_request", return_value=context),
            patch(
                "core.views_users.membership_review_permissions",
                return_value={
                    "membership_can_view": True,
                    "membership_can_add": True,
                    "membership_can_change": True,
                    "membership_can_delete": True,
                    "membership_can_manage": True,
                },
            ),
        ):
            response = self.client.get(reverse("api-user-profile-detail", args=[username]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["summary"]["username"], username)
        self.assertNotIn("currentTimeLabel", payload["summary"])
        self.assertEqual(payload["summary"]["country_code"], "US")
        self.assertEqual(payload["summary"]["irc_nicks"], ["aliceirc"])
        self.assertTrue(all(isinstance(nick, str) for nick in payload["summary"]["irc_nicks"]))
        self.assertNotIn("chatLinks", payload["summary"])
        self.assertNotIn("ircNickLinks", payload["summary"])
        self.assertNotIn("profileCountry", payload["summary"])
        self.assertEqual(payload["summary"]["social_profiles"], [{"platform": "x", "urls": ["https://x.com/alice"]}])
        self.assertEqual(payload["summary"]["website_urls"], ["https://example.com", "plain.example.test/path"])
        self.assertEqual(payload["summary"]["rss_urls"], ["https://example.com/feed.xml"])
        self.assertEqual(payload["groups"]["groups"][0]["role"], "sponsor")
        self.assertEqual(payload["account_setup"]["required_actions"], [{"id": "country-code-missing-alert"}])
        self.assertNotIn("recommended_dismiss_key", payload["account_setup"])
        self.assertEqual(payload["membership"]["entries"][0]["id"], 42)
        self.assertEqual(payload["membership"]["entries"][0]["membership_type"]["code"], "individual")
        self.assertEqual(payload["membership"]["entries"][0]["created_at"], "2024-01-15T12:00:00+00:00")
        self.assertEqual(payload["membership"]["entries"][0]["expires_at"], "2026-04-30T00:00:00+00:00")
        self.assertTrue(payload["membership"]["entries"][0]["is_expiring_soon"])
        self.assertTrue(payload["membership"]["entries"][0]["can_manage"])
        self.assertNotIn("badge", payload["membership"]["entries"][0])
        self.assertNotIn("memberSinceLabel", payload["membership"]["entries"][0])
        self.assertNotIn("expiresLabel", payload["membership"]["entries"][0])
        self.assertNotIn("expiresTone", payload["membership"]["entries"][0])
        self.assertNotIn("management", payload["membership"]["entries"][0])
        self.assertEqual(payload["membership"]["pending_entries"][0]["status"], "on_hold")
        self.assertEqual(payload["membership"]["pending_entries"][0]["organization_name"], "Acme Org")
        self.assertNotIn("badge", payload["membership"]["pending_entries"][0])
        self.assertNotIn("notes", payload["membership"])

    def test_user_profile_detail_api_is_get_only(self) -> None:
        username = "alice"
        login_as_freeipa(self.client, username)

        response = self.client.post(reverse("api-user-profile-detail", args=[username]))
        self.assertEqual(response.status_code, 405)

    def test_user_profile_detail_api_treats_mixed_case_path_as_self_when_resolved_user_matches(self) -> None:
        login_as_freeipa(self.client, "alex")

        profile_user = FreeIPAUser(
            "alex",
            {
                "uid": ["alex"],
                "givenname": ["Alex"],
                "sn": ["Example"],
                "mail": ["alex@example.test"],
                "timezone": ["UTC"],
            },
        )

        with (
            # The real FreeIPAUser.get canonicalises the case of the requested name; patch_freeipa_users does not.
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=lambda _username, **_kwargs: profile_user),
            patch("core.views_users._is_membership_committee_viewer", return_value=False),
            patch("core.views_users.FreeIPAGroup.all", return_value=[]),
            patch("core.views_users.has_enabled_agreements", return_value=False),
            patch("core.views_users.resolve_avatar_urls_for_users", return_value=({"alex": "https://avatars.example/alex.png"}, 1, 0)),
        ):
            response = self.client.get(reverse("api-user-profile-detail", args=["ALEX"]))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["summary"]["is_self"])
        self.assertTrue(payload["groups"]["is_self"])
        self.assertEqual(payload["summary"]["username"], "alex")
        self.assertEqual(payload["membership"]["username"], "alex")
