
import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.test import RequestFactory, TestCase, override_settings

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users
from core.views_auth import FreeIPALoginView


class UserRoutesTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        # The membership committee holds the migration-seeded user directory grant.
        self.enterContext(
            patch_freeipa_users(make_freeipa_user("admin", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]))
        )

    def _user_stub(self, username: str, full_name: str = "", email: str = "") -> SimpleNamespace:
        return SimpleNamespace(
            is_authenticated=True,
            get_username=lambda: username,
            username=username,
            email=email,
            full_name=full_name,
            get_full_name=lambda: full_name,
        )

    def test_user_profile_route_renders(self) -> None:
        username = "admin"
        login_as_freeipa(self.client, username)

        fu = FreeIPAUser(username, {"uid": [username], "givenname": ["A"], "sn": ["Dmin"], "mail": ["a@example.org"]})

        with patch_freeipa_users(fu):
            resp = self.client.get(f"/user/{username}/")

        self.assertEqual(resp.status_code, 200)
        self.assertIn(username, resp.content.decode("utf-8"))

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
    def test_users_list_route_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "admin")

        users = [
            self._user_stub("alice", full_name="Alice User", email="alice@example.org"),
            self._user_stub("bob", full_name="Bob User", email="bob@example.org"),
        ]

        with patch("core.freeipa.user.FreeIPAUser.all", return_value=users):
            resp = self.client.get("/users/")

        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")
        self.assertIn("data-users-root", content)
        self.assertIn("data-users-api-url", content)
        self.assertIn('src="http://localhost:5173/src/entrypoints/users.ts"', content)
        self.assertNotIn('href="/user/alice/"', content)

    def test_users_api_refuses_viewers_without_directory_access_and_non_get_as_json(self) -> None:
        login_as_freeipa(self.client, "nobody")
        nobody = FreeIPAUser("nobody", {"uid": ["nobody"], "memberof_group": []})

        with patch_freeipa_users(nobody):
            denied = self.client.get("/api/v1/users")
            posted = self.client.post("/api/v1/users")

        self.assertEqual((denied.status_code, denied.json()), (403, {"ok": False, "error": "Permission denied."}))
        self.assertEqual((posted.status_code, posted.json()), (405, {"ok": False, "error": "Method not allowed."}))

    def test_users_api_paginates_28_per_page_and_returns_data_only_payload(self) -> None:
        login_as_freeipa(self.client, "admin")

        users = [
            self._user_stub(f"user{i:03d}", email=f"user{i:03d}@example.org")
            for i in range(65)
        ]

        with (
            patch("core.views_users.snapshot_freeipa_users", return_value=users, create=True),
            patch(
                "core.views_users.FreeIPAUser.all",
                side_effect=AssertionError("/api/v1/users must not use FreeIPAUser.all()"),
            ),
        ):
            resp_page_1 = self.client.get("/api/v1/users")
            resp_page_2 = self.client.get("/api/v1/users?page=2")

        self.assertEqual(resp_page_1.status_code, 200)
        payload_page_1 = json.loads(resp_page_1.content)
        payload_page_2 = json.loads(resp_page_2.content)

        self.assertEqual(set(payload_page_1.keys()), {"users", "pagination"})
        self.assertEqual(payload_page_1["pagination"], {
            "count": 65,
            "page": 1,
            "num_pages": 3,
            "page_size": 28,
        })
        self.assertEqual(payload_page_2["pagination"]["count"], 65)
        self.assertEqual(payload_page_2["pagination"]["page"], 2)

        usernames_page_1 = [item["username"] for item in payload_page_1.get("users", [])]
        usernames_page_2 = [item["username"] for item in payload_page_2.get("users", [])]

        self.assertIn("user000", usernames_page_1)
        self.assertIn("user027", usernames_page_1)
        self.assertNotIn("user028", usernames_page_1)
        self.assertIn("user028", usernames_page_2)

    def test_users_api_search_filters_results(self) -> None:
        login_as_freeipa(self.client, "admin")

        users = [
            self._user_stub("alice", full_name="Alice User", email="alice@example.org"),
            self._user_stub("bob", full_name="Bob User", email="bob@example.org"),
        ]

        with (
            patch("core.views_users.snapshot_freeipa_users", return_value=users, create=True),
            patch(
                "core.views_users.FreeIPAUser.all",
                side_effect=AssertionError("/api/v1/users must not use FreeIPAUser.all()"),
            ),
        ):
            resp = self.client.get("/api/v1/users?q=ali")

        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        usernames = [item["username"] for item in payload.get("users", [])]
        self.assertIn("alice", usernames)
        self.assertNotIn("bob", usernames)

    @override_settings(
        AVATAR_PROVIDERS=(
            "avatar.providers.GravatarAvatarProvider",
            "avatar.providers.DefaultAvatarProvider",
        )
    )
    def test_users_api_minimal_payload(self) -> None:
        login_as_freeipa(self.client, "admin")

        users = [
            self._user_stub("alice", full_name="Alice User", email="alice@example.org"),
        ]

        with (
            patch("core.views_users.snapshot_freeipa_users", return_value=users, create=True),
            patch(
                "core.views_users.FreeIPAUser.all",
                side_effect=AssertionError("/api/v1/users must not use FreeIPAUser.all()"),
            ),
        ):
            resp = self.client.get("/api/v1/users")

        self.assertEqual(resp.status_code, 200)
        payload = json.loads(resp.content)
        items = payload.get("users", [])
        self.assertEqual(1, len(items))
        self.assertEqual({"username", "full_name", "avatar_url"}, set(items[0].keys()))
        self.assertEqual("alice", items[0]["username"])
        self.assertEqual("Alice User", items[0]["full_name"])
        self.assertIn("gravatar.com/avatar", items[0]["avatar_url"])

    def test_users_api_empty_response_returns_data_only_payload(self) -> None:
        login_as_freeipa(self.client, "admin")

        with (
            patch("core.views_users.snapshot_freeipa_users", return_value=[], create=True),
            patch(
                "core.views_users.FreeIPAUser.all",
                side_effect=AssertionError("/api/v1/users must not use FreeIPAUser.all()"),
            ),
        ):
            response = self.client.get("/api/v1/users?q=zzz")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload, {
            "users": [],
            "pagination": {
                "count": 0,
                "page": 1,
                "num_pages": 1,
                "page_size": 28,
            },
        })

    def test_users_api_resolves_avatar_once_per_unique_username_within_request(self) -> None:
        login_as_freeipa(self.client, "admin")

        users = [
            self._user_stub("alice", full_name="Alice One", email="alice@example.org"),
            self._user_stub("Alice", full_name="Alice Two", email="alice@example.org"),
            self._user_stub("bob", full_name="Bob User", email="bob@example.org"),
        ]

        avatar_calls: list[str] = []

        def _fake_avatar_url(user: object, width: int, height: int) -> str:
            del width
            del height
            username = str(user.username).strip()
            avatar_calls.append(username)
            return f"https://avatar.example/{username}.png"

        with (
            patch("core.views_users.snapshot_freeipa_users", return_value=users, create=True),
            patch(
                "core.views_users.FreeIPAUser.all",
                side_effect=AssertionError("/api/v1/users must not use FreeIPAUser.all()"),
            ),
            patch("core.avatar_providers.avatar_url", side_effect=_fake_avatar_url),
        ):
            response = self.client.get("/api/v1/users")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        items = payload.get("users", [])
        self.assertEqual(["alice", "Alice", "bob"], [item["username"] for item in items])
        self.assertEqual(
            ["https://avatar.example/alice.png", "https://avatar.example/alice.png", "https://avatar.example/bob.png"],
            [item["avatar_url"] for item in items],
        )
        self.assertEqual(2, len(set(avatar_calls)))
        self.assertEqual(
            2,
            len(avatar_calls),
            msg="Users grid should resolve avatar URLs once per unique identity per request, ignoring username case.",
        )


class LoginRedirectTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        # Logging in stamps the session with the user's password date, read through FreeIPAUser.get.
        self.enterContext(patch_freeipa_users(make_freeipa_user("alice")))

    def test_freeipa_login_post_honors_safe_next_redirect(self) -> None:
        with patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            return_value=SimpleNamespace(),
        ), patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True) as mocked_fetch_full_user:
            mocked_fetch_full_user.return_value = {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.org"],
            }

            response = self.client.post(
                "/login/?next=/organization/13/",
                data={"username": "alice", "password": "pw"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/organization/13/")

    def test_freeipa_login_post_ignores_unsafe_external_next_redirect(self) -> None:
        with patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            return_value=SimpleNamespace(),
        ), patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True) as mocked_fetch_full_user:
            mocked_fetch_full_user.return_value = {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.org"],
            }

            response = self.client.post(
                "/login/?next=https://evil.example/phish/",
                data={"username": "alice", "password": "pw"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/user/alice/")

    def test_anonymous_deep_link_keeps_its_whole_query_string_through_login(self) -> None:
        deep_link = "/membership/requests/?status=pending&page=2&q=a%26b"

        response = self.client.get(deep_link)

        self.assertEqual(response.status_code, 302)
        location = urlsplit(response["Location"])
        self.assertEqual(location.path, "/login/")
        self.assertEqual(parse_qs(location.query), {"next": [deep_link]})

        with patch(
            "core.freeipa.auth_backend.get_freeipa_client",
            autospec=True,
            return_value=SimpleNamespace(),
        ), patch("core.freeipa.user.FreeIPAUser._fetch_full_user", autospec=True) as mocked_fetch_full_user:
            mocked_fetch_full_user.return_value = {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.org"],
            }
            login = self.client.post(response["Location"], data={"username": "alice", "password": "pw"})

        self.assertEqual(login.status_code, 302)
        self.assertEqual(login["Location"], deep_link)

    def test_freeipa_login_view_redirects_to_canonical_user_profile_url(self) -> None:
        factory = RequestFactory()
        request = factory.get("/login/")
        request.user = cast(Any, SimpleNamespace(get_username=lambda: "alice"))

        view = FreeIPALoginView()
        view.request = request

        self.assertEqual(view.get_success_url(), "/user/alice/")
