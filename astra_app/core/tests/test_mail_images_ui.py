
from datetime import UTC, datetime
from unittest.mock import patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import clear_url_caches, reverse, set_script_prefix

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant
from core.permissions import ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import grant_permission, login_as_freeipa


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

    def test_requires_permission(self) -> None:
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            resp = self.client.get(reverse("email-images"))

        self.assertEqual(resp.status_code, 302)

    def test_images_page_get_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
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

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            resp = self.client.get("/email-tools/images/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'data-mail-images-api-url="{reverse("api-email-images-detail")}"')

    def test_images_detail_api_returns_data_only_payload(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        dt = datetime(2026, 1, 1, tzinfo=UTC)

        def _listdir(path: str) -> tuple[list[str], list[str]]:
            if path.rstrip("/") == "mail-images":
                return (["sub"], ["a.png"])
            if path.rstrip("/") == "mail-images/sub":
                return ([], ["b.jpg"])
            raise AssertionError(f"Unexpected listdir path {path!r}")

        def _url(key: str) -> str:
            return f"https://cdn.example/{key}"

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()),
            patch("core.views_mail_images.default_storage.listdir", side_effect=_listdir),
            patch("core.views_mail_images.default_storage.url", side_effect=_url),
            patch("core.views_mail_images.default_storage.size", return_value=123),
            patch("core.views_mail_images.default_storage.get_modified_time", return_value=dt),
        ):
            resp = self.client.get("/api/v1/email-tools/images/detail")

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

        upload = SimpleUploadedFile("logo.png", b"pngbytes", content_type="image/png")

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer),
            patch("core.views_mail_images.default_storage.exists", return_value=False),
            patch("core.views_mail_images.default_storage.save", return_value="mail-images/logo.png") as save,
            patch("core.views_mail_images.default_storage.delete") as delete,
        ):
            upload_resp = self.client.post(
                reverse("api-email-images-upload"),
                data={"upload_path": "", "files": upload},
            )
            delete_resp = self.client.post(
                reverse("api-email-images-delete"),
                data={"key": "mail-images/logo.png"},
            )

        self.assertEqual(upload_resp.status_code, 200)
        self.assertEqual(upload_resp.json(), {"ok": True, "uploaded": 1})
        save.assert_called_once()
        saved_key = save.call_args.args[0]
        self.assertTrue(saved_key.endswith("mail-images/logo.png"))

        self.assertEqual(delete_resp.status_code, 200)
        self.assertEqual(delete_resp.json(), {"ok": True})
        delete.assert_called_once_with("mail-images/logo.png")

    def _post_upload(self, data: dict[str, object]):
        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            return self.client.post(reverse("api-email-images-upload"), data=data)

    def test_upload_rejects_parent_paths_and_missing_files(self) -> None:
        with patch("core.views_mail_images.default_storage.save") as save:
            traversal = self._post_upload(
                {"upload_path": "../secrets", "files": SimpleUploadedFile("a.png", b"x", content_type="image/png")}
            )
            empty = self._post_upload({"upload_path": "logos"})

        self.assertEqual(traversal.status_code, 400)
        self.assertEqual(traversal.json(), {"ok": False, "errors": {"upload_path": ["Upload path must not contain '..'."]}})
        self.assertEqual(empty.status_code, 400)
        self.assertEqual(empty.json(), {"ok": False, "errors": {"files": ["Choose one or more files to upload."]}})
        save.assert_not_called()

    def test_upload_reports_rejected_files_next_to_the_ones_stored(self) -> None:
        def _exists(key: str) -> bool:
            return key == "mail-images/logos/taken.png"

        with (
            patch("core.views_mail_images.default_storage.exists", side_effect=_exists),
            patch("core.views_mail_images.default_storage.save") as save,
        ):
            resp = self._post_upload(
                {
                    "upload_path": "logos",
                    "files": [
                        SimpleUploadedFile("new.png", b"x", content_type="image/png"),
                        SimpleUploadedFile("taken.png", b"x", content_type="image/png"),
                        SimpleUploadedFile("notes.txt", b"x", content_type="text/plain"),
                    ],
                }
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(
            resp.json(),
            {
                "ok": False,
                "uploaded": 1,
                "errors": {
                    "files": [
                        "taken.png: already exists (enable overwrite to replace it).",
                        "notes.txt: only image uploads are allowed.",
                    ]
                },
            },
        )
        self.assertEqual([call.args[0] for call in save.call_args_list], ["mail-images/logos/new.png"])

    def test_upload_overwrite_replaces_existing_file(self) -> None:
        with (
            patch("core.views_mail_images.default_storage.exists", return_value=True),
            patch("core.views_mail_images.default_storage.delete") as delete,
            patch("core.views_mail_images.default_storage.save") as save,
        ):
            resp = self._post_upload(
                {"overwrite": "1", "files": SimpleUploadedFile("logo.png", b"x", content_type="image/png")}
            )

        self.assertEqual(resp.json(), {"ok": True, "uploaded": 1})
        delete.assert_called_once_with("mail-images/logo.png")
        save.assert_called_once()

    def test_delete_rejects_keys_outside_mail_images(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()),
            patch("core.views_mail_images.default_storage.delete") as delete,
        ):
            resp = self.client.post(reverse("api-email-images-delete"), data={"key": "invoices/secret.pdf"})

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json(), {"ok": False, "error": "Invalid image key."})
        delete.assert_not_called()

    def test_image_mutation_apis_require_permission_and_post(self) -> None:
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=alice),
            patch("core.views_mail_images.default_storage.delete") as delete,
        ):
            denied = [
                self.client.post(reverse("api-email-images-upload"), data={}),
                self.client.post(reverse("api-email-images-delete"), data={"key": "mail-images/logo.png"}),
            ]
        self.assertEqual([resp.status_code for resp in denied], [403, 403])
        delete.assert_not_called()

        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            wrong_method = [
                self.client.get(reverse("api-email-images-upload")),
                self.client.get(reverse("api-email-images-delete")),
                self.client.post(reverse("email-images"), data={"action": "delete", "key": "mail-images/logo.png"}),
            ]
        self.assertEqual([resp.status_code for resp in wrong_method], [405, 405, 405])
        self.assertEqual(wrong_method[0].json(), {"ok": False, "error": "Method not allowed."})
