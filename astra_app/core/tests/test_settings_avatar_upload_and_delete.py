
import json
from io import BytesIO
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from core.avatar_storage import avatar_path_handler
from core.models import RateLimitCounter
from core.views_settings.avatar import (
    _detect_avatar_provider,
    settings_avatar_delete_api,
    settings_avatar_upload_api,
)

_TEST_MEDIA_ROOT = Path(mkdtemp(prefix="alx_test_media_avatars_"))

_LOCAL_AVATAR_SETTINGS = {
    "STORAGES": {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    "MEDIA_ROOT": _TEST_MEDIA_ROOT,
    "AVATAR_STORAGE_DIR": "avatars",
    "AVATAR_PROVIDERS": (
        "core.avatar_providers.LocalS3AvatarProvider",
        "avatar.providers.GravatarAvatarProvider",
        "avatar.providers.DefaultAvatarProvider",
    ),
}


class SettingsAvatarUploadAndDeleteTests(TestCase):
    def setUp(self) -> None:
        # Throttle counters would otherwise carry across tests that upload as the same user.
        RateLimitCounter.objects.all().delete()

    def _auth_user(self, username: str = "alice", email: str = "alice@example.org"):
        return SimpleNamespace(
            is_authenticated=True,
            get_username=lambda: username,
            username=username,
            email=email,
        )

    def _make_upload(
        self,
        *,
        color: tuple[int, int, int],
        size: tuple[int, int] = (8, 8),
    ) -> SimpleUploadedFile:
        buf = BytesIO()
        Image.new("RGB", size, color=color).save(buf, format="PNG")
        return SimpleUploadedFile(
            "avatar.png",
            buf.getvalue(),
            content_type="image/png",
        )

    def _upload(self, user, data: dict[str, object]):
        request = RequestFactory().post(reverse("api-settings-avatar-upload"), data=data)
        request.user = user
        return settings_avatar_upload_api(request)

    def _delete(self, user):
        request = RequestFactory().post(reverse("api-settings-avatar-delete"))
        request.user = user
        return settings_avatar_delete_api(request)

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_avatar_upload_overwrites_previous_upload(self) -> None:
        user = self._auth_user("alice", "alice@example.org")

        key = avatar_path_handler(instance=SimpleNamespace(user=user), ext="png")
        full_path = Path(default_storage.path(key))

        resp1 = self._upload(user, {"avatar": self._make_upload(color=(10, 20, 30))})
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(json.loads(resp1.content), {"ok": True})
        self.assertTrue(full_path.exists())
        first_bytes = full_path.read_bytes()

        resp2 = self._upload(user, {"avatar": self._make_upload(color=(200, 10, 10))})
        self.assertEqual(resp2.status_code, 200)
        self.assertTrue(full_path.exists())
        second_bytes = full_path.read_bytes()
        self.assertNotEqual(first_bytes, second_bytes)

        resp3 = self._delete(user)
        self.assertEqual(resp3.status_code, 200)
        self.assertEqual(json.loads(resp3.content), {"ok": True})
        self.assertFalse(full_path.exists())

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_avatar_upload_rejects_missing_and_invalid_files(self) -> None:
        # A user no other test uploads for, so the shared media root starts without their avatar.
        user = self._auth_user("bob", "bob@example.org")
        not_an_image = SimpleUploadedFile("avatar.png", b"not an image", content_type="image/png")

        for data, error in (
            ({}, "No avatar file provided."),
            ({"avatar": not_an_image}, "Invalid image file."),
        ):
            with self.subTest(error=error):
                response = self._upload(user, data)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(json.loads(response.content), {"ok": False, "error": error})

        key = avatar_path_handler(instance=SimpleNamespace(user=user), ext="png")
        self.assertFalse(default_storage.exists(key))

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_avatar_delete_reports_storage_failure(self) -> None:
        with (
            patch("core.views_settings.avatar.default_storage.delete", side_effect=OSError("storage down")),
            self.assertLogs("core.views_settings", "ERROR"),
        ):
            response = self._delete(self._auth_user())

        self.assertEqual(response.status_code, 500)
        self.assertEqual(json.loads(response.content), {"ok": False, "error": "Failed to delete avatar."})

    def test_avatar_apis_reject_get(self) -> None:
        for view in (settings_avatar_upload_api, settings_avatar_delete_api):
            with self.subTest(view=view.__name__):
                request = RequestFactory().get("/api/v1/settings/avatar/")
                request.user = self._auth_user()

                response = view(request)

                self.assertEqual(response.status_code, 405)
                self.assertEqual(json.loads(response.content), {"ok": False, "error": "Method not allowed."})

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_detect_avatar_provider_prefers_local_when_present(self) -> None:
        user = self._auth_user("alice", "alice@example.org")

        key = avatar_path_handler(instance=SimpleNamespace(user=user), ext="png")
        default_storage.save(key, self._make_upload(color=(10, 20, 30)))

        provider_path, avatar_url = _detect_avatar_provider(user)
        self.assertEqual(provider_path, "core.avatar_providers.LocalS3AvatarProvider")
        self.assertTrue(avatar_url)

    @override_settings(**_LOCAL_AVATAR_SETTINGS, AVATAR_CACHE_ENABLED=True, AVATAR_CACHE_TIMEOUT=3600)
    def test_avatar_upload_invalidates_django_avatar_cache(self) -> None:
        from avatar.templatetags.avatar_tags import avatar_url

        cache.clear()

        user = self._auth_user("alice", "alice@example.org")

        before = avatar_url(user, 50, 50)
        self.assertTrue(before)

        resp = self._upload(user, {"avatar": self._make_upload(color=(10, 20, 30))})
        self.assertEqual(resp.status_code, 200)

        after = avatar_url(user, 50, 50)
        self.assertTrue(after)
        self.assertNotEqual(before, after)

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_failures_around_an_upload_do_not_lose_it(self) -> None:
        user = self._auth_user("carol", "carol@example.org")
        key = avatar_path_handler(instance=SimpleNamespace(user=user), ext="png")

        with (
            patch("core.views_settings.avatar.default_storage.delete", side_effect=OSError("cannot remove old")),
            patch("avatar.utils.invalidate_cache", side_effect=RuntimeError("cache down")),
        ):
            response = self._upload(user, {"avatar": self._make_upload(color=(10, 20, 30))})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(default_storage.exists(key))

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_a_broken_provider_falls_through_to_the_next(self) -> None:
        with (
            override_settings(AVATAR_PROVIDERS=("core.no.SuchProvider", "avatar.providers.GravatarAvatarProvider",
                                                "avatar.providers.DefaultAvatarProvider")),
            patch("avatar.providers.GravatarAvatarProvider.get_avatar_url", side_effect=OSError("DNS")),
        ):
            provider_path, avatar_url = _detect_avatar_provider(self._auth_user())

        self.assertEqual(provider_path, "avatar.providers.DefaultAvatarProvider")
        self.assertTrue(avatar_url)

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_avatar_upload_resizes_large_images(self) -> None:
        user = self._auth_user("alice", "alice@example.org")

        key = avatar_path_handler(instance=SimpleNamespace(user=user), ext="png")
        full_path = Path(default_storage.path(key))

        resp = self._upload(user, {"avatar": self._make_upload(color=(10, 20, 30), size=(1000, 700))})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(full_path.exists())

        with Image.open(full_path) as stored:
            width, height = stored.size
        self.assertLessEqual(max(width, height), 512)

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_avatar_upload_rejects_images_that_would_be_costly_to_decode(self) -> None:
        user = self._auth_user("carol", "carol@example.org")

        def upload_as(fmt: str, image: Image.Image) -> SimpleUploadedFile:
            buf = BytesIO()
            image.save(buf, format=fmt)
            return SimpleUploadedFile(f"avatar.{fmt.lower()}", buf.getvalue())

        # Mode "1" keeps the file tiny while the header declares far more pixels than the budget.
        bomb = upload_as("PNG", Image.new("1", (10_000, 10_000)))
        valid_but_over_cap = self._make_upload(color=(10, 20, 30), size=(64, 64))
        for name, upload, max_bytes in (
            ("pixel budget", bomb, 5 * 1024 * 1024),
            ("byte cap", valid_but_over_cap, 16),
            ("bmp", upload_as("BMP", Image.new("RGB", (8, 8))), 5 * 1024 * 1024),
            ("tiff", upload_as("TIFF", Image.new("RGB", (8, 8))), 5 * 1024 * 1024),
        ):
            with self.subTest(name), override_settings(IMAGE_UPLOAD_MAX_BYTES=max_bytes):
                response = self._upload(user, {"avatar": upload})

                self.assertEqual(response.status_code, 400)

        key = avatar_path_handler(instance=SimpleNamespace(user=user), ext="png")
        self.assertFalse(default_storage.exists(key))

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_avatar_upload_accepts_jpeg_gif_and_webp(self) -> None:
        user = self._auth_user("dave", "dave@example.org")

        for fmt in ("JPEG", "GIF", "WEBP"):
            with self.subTest(fmt):
                buf = BytesIO()
                Image.new("RGB", (8, 8), color=(1, 2, 3)).save(buf, format=fmt)

                response = self._upload(user, {"avatar": SimpleUploadedFile("a", buf.getvalue())})

                self.assertEqual(response.status_code, 200)

    @override_settings(**_LOCAL_AVATAR_SETTINGS)
    def test_avatar_upload_is_throttled_per_user(self) -> None:
        user = self._auth_user("erin", "erin@example.org")

        for _ in range(10):
            self.assertEqual(self._upload(user, {"avatar": self._make_upload(color=(1, 2, 3))}).status_code, 200)

        response = self._upload(user, {"avatar": self._make_upload(color=(1, 2, 3))})
        self.assertEqual(response.status_code, 429)

        other = self._auth_user("frank", "frank@example.org")
        self.assertEqual(self._upload(other, {"avatar": self._make_upload(color=(1, 2, 3))}).status_code, 200)
