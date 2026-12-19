
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import clear_url_caches, reverse, set_script_prefix
from PIL import Image

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant
from core.permissions import ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users


def _image_bytes(image_format: str) -> bytes:
    out = BytesIO()
    Image.new("RGB", (2, 2), color=(200, 10, 10)).save(out, format=image_format)
    return out.getvalue()


class MailImagesUiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

    def _reviewer(self) -> FreeIPAUser:
        return FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )

    def test_images_page_get_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(self._reviewer()):
            resp = self.client.get(reverse("email-images"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-mail-images-root=""')
        self.assertContains(resp, f'data-mail-images-api-url="{reverse("api-email-images-detail")}"')
        self.assertContains(resp, 'data-mail-images-upload-url="/api/v1/email-tools/images/upload"')
        self.assertContains(resp, 'data-mail-images-delete-url="/api/v1/email-tools/images/delete"')
        self.assertNotContains(resp, "How To Use Images in Email Templates")
        self.assertContains(resp, "Loading images...")

    def test_images_page_get_renders_prefixed_named_api_route(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        original_force_script_name = settings.FORCE_SCRIPT_NAME

        clear_url_caches()
        settings.FORCE_SCRIPT_NAME = "/prefix"
        set_script_prefix("/prefix/")
        self.addCleanup(set_script_prefix, "/")

        def restore_force_script_name() -> None:
            settings.FORCE_SCRIPT_NAME = original_force_script_name
            clear_url_caches()

        self.addCleanup(restore_force_script_name)

        with patch_freeipa_users(self._reviewer()):
            resp = self.client.get("/email-tools/images/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'data-mail-images-api-url="{reverse("api-email-images-detail")}"')

    def test_images_detail_api_returns_data_only_payload(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        dt = datetime(2026, 1, 1, tzinfo=UTC)
        # One ListObjectsV2 call already carries size and mtime, so no per-image HEAD request is needed.
        storage = MagicMock()
        storage.bucket.objects.filter.return_value = [
            SimpleNamespace(key="mail-images/sub/b.jpg", size=123, last_modified=dt),
            SimpleNamespace(key="mail-images/", size=0, last_modified=dt),
            SimpleNamespace(key="mail-images/a.png", size=123, last_modified=dt),
        ]
        storage.url.side_effect = lambda key: f"https://cdn.example/{key}"

        with (
            patch_freeipa_users(self._reviewer()),
            patch("core.views_mail_images.default_storage", storage),
        ):
            resp = self.client.get("/api/v1/email-tools/images/detail")

        storage.bucket.objects.filter.assert_called_once_with(Prefix="mail-images/")
        storage.size.assert_not_called()
        storage.get_modified_time.assert_not_called()
        storage.listdir.assert_not_called()

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["mail_images_prefix"], "mail-images/")
        self.assertEqual(payload["example_image_url"], "https://cdn.example/mail-images/path/to/image.png")
        self.assertEqual(
            payload["images"],
            [
                {
                    "key": "mail-images/a.png",
                    "relative_key": "a.png",
                    "url": "https://cdn.example/mail-images/a.png",
                    "size_bytes": 123,
                    "modified_at": "2026-01-01T00:00:00+00:00",
                },
                {
                    "key": "mail-images/sub/b.jpg",
                    "relative_key": "sub/b.jpg",
                    "url": "https://cdn.example/mail-images/sub/b.jpg",
                    "size_bytes": 123,
                    "modified_at": "2026-01-01T00:00:00+00:00",
                },
            ],
        )
        self.assertNotIn("delete_url", payload)
        self.assertNotIn("upload_url", payload)
        self.assertNotIn("modified_display", payload)

    def test_upload_and_delete(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        upload = SimpleUploadedFile("logo.png", _image_bytes("PNG"), content_type="image/png")

        with (
            patch_freeipa_users(reviewer),
            patch("core.views_mail_images.default_storage.exists", return_value=False),
            patch("core.views_mail_images.default_storage.save", return_value="mail-images/logo.png") as save,
            patch("core.views_mail_images.default_storage.delete") as delete,
        ):
            upload_resp = self.client.post(
                reverse("api-email-images-upload"),
                data={"upload_path": "", "file": upload},
            )
            delete_resp = self.client.post(
                reverse("api-email-images-delete"),
                data={"key": "mail-images/logo.png"},
            )

        self.assertEqual(upload_resp.status_code, 200)
        self.assertEqual(upload_resp.json(), {"ok": True})
        save.assert_called_once()
        saved_key = save.call_args.args[0]
        self.assertTrue(saved_key.endswith("mail-images/logo.png"))

        self.assertEqual(delete_resp.status_code, 200)
        self.assertEqual(delete_resp.json(), {"ok": True})
        delete.assert_called_once_with("mail-images/logo.png")

    def _post_upload(self, data: dict[str, object]):
        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(self._reviewer()):
            return self.client.post(reverse("api-email-images-upload"), data=data)

    def test_upload_rejects_parent_paths_and_missing_file(self) -> None:
        with patch("core.views_mail_images.default_storage.save") as save:
            traversal = self._post_upload(
                {"upload_path": "../secrets", "file": SimpleUploadedFile("a.png", _image_bytes("PNG"))}
            )
            empty = self._post_upload({"upload_path": "logos"})

        self.assertEqual(traversal.status_code, 400)
        self.assertEqual(traversal.json(), {"ok": False, "errors": {"upload_path": ["Upload path must not contain '..'."]}})
        self.assertEqual(empty.status_code, 400)
        self.assertEqual(empty.json(), {"ok": False, "errors": {"file": ["Choose a file to upload."]}})
        save.assert_not_called()

    def test_upload_refuses_existing_file_without_overwrite(self) -> None:
        with (
            patch("core.views_mail_images.default_storage.exists", return_value=True),
            patch("core.views_mail_images.default_storage.save") as save,
        ):
            resp = self._post_upload(
                {"upload_path": "logos", "file": SimpleUploadedFile("taken.png", _image_bytes("PNG"))}
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.json(),
            {"ok": False, "errors": {"file": ["taken.png: already exists (enable overwrite to replace it)."]}},
        )
        save.assert_not_called()

    def test_upload_refuses_anything_that_is_not_a_decodable_raster_image(self) -> None:
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        too_big = _image_bytes("PNG") + b"\0" * settings.IMAGE_UPLOAD_MAX_BYTES
        cases = {
            "svg declared as svg": SimpleUploadedFile("x.svg", svg, content_type="image/svg+xml"),
            "svg declared as png": SimpleUploadedFile("x.png", svg, content_type="image/png"),
            "html declared as png": SimpleUploadedFile("x.png", b"<html><script>1</script></html>", content_type="image/png"),
            "over the byte cap": SimpleUploadedFile("big.png", too_big, content_type="image/png"),
        }
        for label, upload in cases.items():
            with (
                self.subTest(label),
                patch("core.views_mail_images.default_storage.exists", return_value=False),
                patch("core.views_mail_images.default_storage.save") as save,
            ):
                resp = self._post_upload({"file": upload})

                self.assertEqual(resp.status_code, 400)
                self.assertEqual(list(resp.json()["errors"]), ["file"])
                save.assert_not_called()

    def test_upload_stores_a_png_whatever_the_client_declared(self) -> None:
        with (
            patch("core.views_mail_images.default_storage.exists", return_value=False),
            patch("core.views_mail_images.default_storage.save") as save,
        ):
            # A JPEG sent as "page.html" must not reach S3 under a name or type that serves it as HTML.
            resp = self._post_upload(
                {"file": SimpleUploadedFile("page.html", _image_bytes("JPEG"), content_type="text/html")}
            )

        self.assertEqual(resp.status_code, 200)
        key, stored = save.call_args.args
        self.assertEqual(key, "mail-images/page.png")
        self.assertEqual(stored.read(8), b"\x89PNG\r\n\x1a\n")

    def test_upload_takes_a_single_file(self) -> None:
        with (
            patch("core.views_mail_images.default_storage.exists", return_value=False),
            patch("core.views_mail_images.default_storage.save") as save,
        ):
            resp = self._post_upload(
                {
                    "file": [
                        SimpleUploadedFile("one.png", _image_bytes("PNG")),
                        SimpleUploadedFile("two.png", _image_bytes("PNG")),
                    ]
                }
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json(), {"ok": False, "errors": {"file": ["Upload one image at a time."]}})
        save.assert_not_called()

    def test_upload_overwrite_replaces_existing_file(self) -> None:
        with (
            patch("core.views_mail_images.default_storage.exists", return_value=True),
            patch("core.views_mail_images.default_storage.delete") as delete,
            patch("core.views_mail_images.default_storage.save") as save,
        ):
            resp = self._post_upload({"overwrite": "1", "file": SimpleUploadedFile("logo.png", _image_bytes("PNG"))})

        self.assertEqual(resp.json(), {"ok": True})
        delete.assert_called_once_with("mail-images/logo.png")
        save.assert_called_once()

    def test_delete_rejects_keys_outside_mail_images(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        keys = [
            "invoices/secret.pdf",
            "mail-images/../invoices/x.pdf",
            "mail-images/a/../../avatars/u.png",
            "/mail-images/..\\invoices/x.pdf",
            "mail-images/",
        ]
        with (
            patch_freeipa_users(self._reviewer()),
            patch("core.views_mail_images.default_storage.delete") as delete,
        ):
            for key in keys:
                with self.subTest(key=key):
                    resp = self.client.post(reverse("api-email-images-delete"), data={"key": key})

                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(resp.json(), {"ok": False, "error": "Invalid image key."})
        delete.assert_not_called()

    def test_delete_removes_nested_image_with_a_normalised_key(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        with (
            patch_freeipa_users(self._reviewer()),
            patch("core.views_mail_images.default_storage.delete") as delete,
        ):
            resp = self.client.post(reverse("api-email-images-delete"), data={"key": "mail-images/sub/./pic.png"})

        self.assertEqual(resp.status_code, 200)
        delete.assert_called_once_with("mail-images/sub/pic.png")

    def test_image_mutation_apis_require_permission_and_post(self) -> None:
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        with (
            patch_freeipa_users(alice),
            patch("core.views_mail_images.default_storage.delete") as delete,
        ):
            denied = [
                self.client.post(reverse("api-email-images-upload"), data={}),
                self.client.post(reverse("api-email-images-delete"), data={"key": "mail-images/logo.png"}),
            ]
        self.assertEqual([resp.status_code for resp in denied], [403, 403])
        delete.assert_not_called()

        login_as_freeipa(self.client, "reviewer")
        with patch_freeipa_users(self._reviewer()):
            wrong_method = [
                self.client.get(reverse("api-email-images-upload")),
                self.client.get(reverse("api-email-images-delete")),
                self.client.post(reverse("email-images"), data={"action": "delete", "key": "mail-images/logo.png"}),
            ]
        self.assertEqual([resp.status_code for resp in wrong_method], [405, 405, 405])
        self.assertEqual(wrong_method[0].json(), {"ok": False, "error": "Method not allowed."})
