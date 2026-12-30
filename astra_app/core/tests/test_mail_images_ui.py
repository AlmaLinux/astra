
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipType
from core.permissions import ASTRA_ADD_SEND_MAIL, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.tests.utils_test_data import (
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)


def _image_bytes(image_format: str) -> bytes:
    out = BytesIO()
    Image.new("RGB", (2, 2), color=(200, 10, 10)).save(out, format=image_format)
    return out.getvalue()


class MailImagesUiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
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
        self.assertNotContains(resp, "How to use images in email templates")
        self.assertContains(resp, "Loading images...")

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
                    "used_by_system_email": False,
                    "relative_key": "a.png",
                    "url": "https://cdn.example/mail-images/a.png",
                    "size_bytes": 123,
                    "modified_at": "2026-01-01T00:00:00+00:00",
                },
                {
                    "key": "mail-images/sub/b.jpg",
                    "used_by_system_email": False,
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

    def test_upload_refuses_an_image_with_too_many_pixels(self) -> None:
        # A small file can declare a huge canvas, so the byte cap alone does not protect the server.
        with (
            override_settings(IMAGE_UPLOAD_MAX_PIXELS=1),
            patch("core.views_mail_images.default_storage.save") as save,
        ):
            resp = self._post_upload({"file": SimpleUploadedFile("bomb.png", _image_bytes("PNG"))})

        self.assertEqual(
            resp.json()["errors"],
            {"file": ["bomb.png: Image dimensions are too large: at most 1 x 1 pixels, or the same area in another shape."]},
        )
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

    def test_upload_says_which_storage_step_failed(self) -> None:
        cases = (
            # the call that fails, whether the file is already there, the refusal
            ("exists", False, "logo.png: failed to check if file exists."),
            ("delete", True, "logo.png: failed to delete existing file."),
            ("save", False, "logo.png: failed to upload."),
        )
        for failing, present, refusal in cases:
            calls = {name: MagicMock(return_value=present) for name in ("exists", "delete", "save")}
            calls[failing].side_effect = OSError("unreachable")
            with (
                self.subTest(failing=failing),
                patch("core.views_mail_images.default_storage.exists", calls["exists"]),
                patch("core.views_mail_images.default_storage.delete", calls["delete"]),
                patch("core.views_mail_images.default_storage.save", calls["save"]),
            ):
                resp = self._post_upload({"overwrite": "1", "file": SimpleUploadedFile("logo.png", _image_bytes("PNG"))})

                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.json(), {"ok": False, "errors": {"file": [refusal]}})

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

    def _use_images_in_system_emails(self) -> None:
        """One image behind a configured email, one behind a layout of a membership type's approval mail."""
        EmailTemplate.objects.update_or_create(
            name=settings.PASSWORD_RESET_EMAIL_TEMPLATE_NAME,
            defaults={"html_content": "<img src=\"{% inline_image 'mail-images/brand/./logo.png' %}\">"},
        )
        EmailTemplate.objects.create(
            name="mirror-layout",
            html_content='<img src="https://cdn.example/mail-images/mirror%20banner.png?v=1">{% block content %}{% endblock %}',
        )
        approval = EmailTemplate.objects.create(name="approved-mirror", html_content='{% extends "mirror-layout" %}')
        MembershipType.objects.update_or_create(
            code="mirror", defaults={"name": "Mirror", "category_id": "mirror", "acceptance_template": approval}
        )
        # Used by no email Astra sends itself.
        EmailTemplate.objects.create(name="newsletter", html_content="{% inline_image 'mail-images/news.png' %}")

    def _write_attempts(self) -> dict[str, tuple[str, dict[str, object]]]:
        def upload(folder: str, name: str, image_format: str = "PNG") -> tuple[str, dict[str, object]]:
            file = SimpleUploadedFile(name, _image_bytes(image_format))
            return "api-email-images-upload", {"upload_path": folder, "overwrite": "1", "file": file}

        def delete(key: str) -> tuple[str, dict[str, object]]:
            return "api-email-images-delete", {"key": key}

        return {
            "overwrite": upload("brand", "logo.png"),
            "overwrite with another format, stored as PNG": upload("brand", "logo.jpg", "JPEG"),
            "overwrite through a dotted folder": upload("./brand/", "logo.png"),
            "overwrite an image of a layout": upload("", "mirror banner.png"),
            "delete": delete("mail-images/brand/logo.png"),
            "delete by another spelling": delete("mail-images/brand\\.\\logo.png"),
            "delete an image of a layout": delete("mail-images/mirror banner.png"),
        }

    def test_images_of_system_emails_are_changed_only_with_the_system_template_permission(self) -> None:
        self._use_images_in_system_emails()
        login_as_freeipa(self.client, "reviewer")
        refusal = "Astra's own emails use this image. Changing it needs the system email template permission."

        with (
            patch_freeipa_users(self._reviewer()),
            patch("core.views_mail_images.default_storage.exists", return_value=True),
            patch("core.views_mail_images.default_storage.delete") as delete,
            patch("core.views_mail_images.default_storage.save") as save,
        ):
            for attempt, (route, data) in self._write_attempts().items():
                with self.subTest(attempt=attempt):
                    response = self.client.post(reverse(route), data=data)

                    self.assertIn(refusal, response.content.decode())
                    self.assertEqual(response.status_code, 400 if route.endswith("upload") else 403)
            delete.assert_not_called()
            save.assert_not_called()

        grant_permission("reviewer", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)
        # A new user object: permissions are remembered on the one that asked.
        with (
            patch_freeipa_users(self._reviewer()),
            patch("core.views_mail_images.default_storage.exists", return_value=True),
            patch("core.views_mail_images.default_storage.delete"),
            patch("core.views_mail_images.default_storage.save"),
        ):
            for attempt, (route, data) in self._write_attempts().items():
                with self.subTest(permitted=attempt):
                    self.assertEqual(self.client.post(reverse(route), data=data).json(), {"ok": True})

    def test_other_images_stay_open_to_send_mail_and_the_list_says_which_are_not(self) -> None:
        self._use_images_in_system_emails()
        login_as_freeipa(self.client, "reviewer")
        dt = datetime(2026, 1, 1, tzinfo=UTC)
        keys = ["mail-images/brand/logo.png", "mail-images/mirror banner.png", "mail-images/news.png", "mail-images/logo.png"]
        storage = MagicMock()
        storage.bucket.objects.filter.return_value = [SimpleNamespace(key=key, size=1, last_modified=dt) for key in keys]
        storage.url.side_effect = lambda key: f"https://cdn.example/{key}"
        storage.exists.return_value = True

        with patch_freeipa_users(self._reviewer()), patch("core.views_mail_images.default_storage", storage):
            listed = self.client.get(reverse("api-email-images-detail")).json()
            replaced = self.client.post(
                reverse("api-email-images-upload"),
                data={"overwrite": "1", "file": SimpleUploadedFile("news.png", _image_bytes("PNG"))},
            )
            deleted = self.client.post(reverse("api-email-images-delete"), data={"key": "mail-images/logo.png"})

        self.assertFalse(listed["can_edit_system_templates"])
        self.assertEqual(
            {image["key"] for image in listed["images"] if image["used_by_system_email"]},
            {"mail-images/brand/logo.png", "mail-images/mirror banner.png"},
        )
        self.assertEqual([replaced.json(), deleted.json()], [{"ok": True}, {"ok": True}])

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
