
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import RequestFactory, TestCase, override_settings
from django.utils.functional import SimpleLazyObject

from core import views_users
from core.avatar_providers import resolve_avatar_urls_for_users
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import request_with_session


class ProfileAvatarRenderingTests(TestCase):
    def _auth_user(self, username: str = "alice", email: str = "a@example.org"):
        # Minimal shape for templates + avatar providers.
        return SimpleNamespace(
            is_authenticated=True,
            get_username=lambda: username,
            username=username,
            email=email,
        )

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        AVATAR_PROVIDERS=(
            "avatar.providers.GravatarAvatarProvider",
            "avatar.providers.DefaultAvatarProvider",
        ),
    )
    def test_user_profile_detail_renders_gravatar_url_when_email_present(self):
        factory = RequestFactory()
        request = factory.get("/")
        request_with_session(request)
        request.user = self._auth_user(email="a@example.org")

        fake_user = FreeIPAUser(
            "alice",
            user_data={
                "uid": ["alice"],
                "mail": ["a@example.org"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "memberof_group": [],
            },
        )

        with (
            patch("core.views_users._get_full_user", autospec=True) as mocked_get_full_user,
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
            mocked_get_full_user.return_value = fake_user
            response = views_users.user_profile_detail_api(request, "alice")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertIn("gravatar.com/avatar", payload["summary"]["avatar_url"])

    @override_settings(
        FREEIPA_HOST="ipa.test",
        FREEIPA_VERIFY_SSL=False,
        FREEIPA_SERVICE_USER="svc",
        FREEIPA_SERVICE_PASSWORD="pw",
        AVATAR_PROVIDERS=(
            "avatar.providers.GravatarAvatarProvider",
            "avatar.providers.DefaultAvatarProvider",
        ),
    )
    def test_user_profile_detail_avatar_flow_works_with_freeipa_lazy_user(self):
        factory = RequestFactory()
        request = factory.get("/")
        request_with_session(request)

        fu = FreeIPAUser(
            "alice",
            user_data={
                "uid": ["alice"],
                "mail": ["a@example.org"],
                "givenname": ["Alice"],
                "sn": ["User"],
            },
        )

        # This matches production: AuthenticationMiddleware sets request.user
        # to a SimpleLazyObject.
        request.user = SimpleLazyObject(lambda: fu)

        with (
            patch("core.views_users._get_full_user", autospec=True) as mocked_get_full_user,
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
            mocked_get_full_user.return_value = fu
            response = views_users.user_profile_detail_api(request, "alice")

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertIn("gravatar.com/avatar", payload["summary"]["avatar_url"])


class PrivateUserAvatarTests(TestCase):
    def test_private_users_never_get_an_email_hash_avatar(self) -> None:
        # django-avatar caches a user's URL for every viewer, so even the private user's own
        # (unredacted) view must not put a hash of their email into it.
        private_user = FreeIPAUser(
            "alice",
            user_data={"uid": ["alice"], "mail": ["alice@private.example"], "fasIsPrivate": ["TRUE"]},
        )
        public_user = FreeIPAUser("bob", user_data={"uid": ["bob"], "mail": ["bob@example.org"]})

        with patch("core.avatar_providers.default_storage.exists", autospec=True, return_value=False):
            urls, _resolved, _fallbacks = resolve_avatar_urls_for_users([private_user, public_user], width=50, height=50)

        self.assertNotIn(hashlib.md5(b"alice@private.example").hexdigest(), urls["alice"])
        self.assertNotIn(hashlib.sha256(b"alice@private.example").hexdigest(), urls["alice"])
        self.assertIn(hashlib.md5(b"bob@example.org").hexdigest(), urls["bob"])


class PrivateUserIdenticonTests(TestCase):
    def _urls(self, *users: object) -> dict[str, str]:
        with patch("core.avatar_providers.default_storage.exists", autospec=True, return_value=False):
            urls, _resolved, _fallbacks = resolve_avatar_urls_for_users(list(users), width=50, height=50)
        return urls

    def test_private_user_gets_forced_username_identicon(self) -> None:
        # Mixed case: the image must not depend on how upstream data capitalises the username.
        private_user = SimpleNamespace(username="Alice", email="alice@private.example", fas_is_private=True)

        url = self._urls(private_user)["alice"]

        self.assertIn("gravatar.com/avatar/", url)
        self.assertIn(hashlib.md5(b"alice").hexdigest(), url)
        self.assertIn("f=y", url)
        self.assertIn("d=identicon", url)
        self.assertNotIn(hashlib.md5(b"alice@private.example").hexdigest(), url)

    def test_public_user_url_is_unchanged(self) -> None:
        public_user = FreeIPAUser("bob", user_data={"uid": ["bob"], "mail": ["bob@example.org"]})

        url = self._urls(public_user)["bob"]

        self.assertIn(hashlib.md5(b"bob@example.org").hexdigest(), url)
        self.assertNotIn("f=y", url)

    def test_private_user_with_uploaded_avatar_keeps_local_url(self) -> None:
        private_user = FreeIPAUser(
            "alice",
            user_data={"uid": ["alice"], "mail": ["alice@private.example"], "fasIsPrivate": ["TRUE"]},
        )

        with (
            patch("core.avatar_providers.default_storage.exists", autospec=True, return_value=True),
            patch("core.avatar_providers.default_storage.url", autospec=True, return_value="https://media.test/a.png"),
        ):
            urls, _resolved, _fallbacks = resolve_avatar_urls_for_users([private_user], width=50, height=50)

        self.assertEqual(urls["alice"], "https://media.test/a.png")


class DefaultAvatarAssetTests(TestCase):
    @override_settings(AVATAR_PROVIDERS=("avatar.providers.DefaultAvatarProvider",))
    def test_default_avatar_url_points_at_an_existing_static_file(self) -> None:
        user = SimpleNamespace(username="alice")

        urls, _resolved, _fallbacks = resolve_avatar_urls_for_users([user], width=50, height=50)

        static_path = urls["alice"].removeprefix(settings.STATIC_URL)
        self.assertIsNotNone(finders.find(static_path), urls["alice"])
