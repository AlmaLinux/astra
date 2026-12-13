
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipType
from core.permissions import ASTRA_ADD_SEND_MAIL
from core.tests.utils_test_data import ensure_core_categories, grant_permission, login_as_freeipa


class EmailTemplatesUiTests(TestCase):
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

    def test_requires_permission(self) -> None:
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            resp = self.client.get(reverse("email-templates"))

        self.assertEqual(resp.status_code, 302)

    def test_template_content_api_feeds_the_compose_template_selector(self) -> None:
        template = EmailTemplate.objects.create(
            name="t-content",
            subject="Hello {{ username }}",
            content="Text body",
            html_content="<p>HTML body</p>",
        )
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            resp = self.client.get(reverse("api-email-template-content", args=[template.pk]))
            missing = self.client.get(reverse("api-email-template-content", args=[template.pk + 1000]))

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {"subject": "Hello {{ username }}", "html_content": "<p>HTML body</p>", "text_content": "Text body"},
        )
        self.assertEqual(missing.status_code, 404)

        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=alice):
            denied = self.client.get(reverse("api-email-template-content", args=[template.pk]))
        self.assertEqual(denied.status_code, 403)

    def test_templates_page_get_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        EmailTemplate.objects.create(
            name="shell-template",
            description="Shell template",
            subject="Subject",
            content="Text",
            html_content="<p>HTML</p>",
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            resp = self.client.get(reverse("email-templates"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-email-templates-root=""')
        self.assertContains(resp, 'data-email-templates-api-url="/api/v1/email-tools/templates/detail"')
        self.assertContains(resp, f'data-email-template-create-url="{reverse("email-template-create")}"')
        self.assertContains(
            resp,
            'data-email-template-delete-url-template="/api/v1/email-tools/templates/__template_id__/delete"',
        )
        self.assertContains(resp, "Loading templates...")

    def test_template_create_get_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            resp = self.client.get(reverse("email-template-create"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-email-template-editor-root=""')
        self.assertContains(resp, "src/entrypoints/emailTemplateEditor.ts")
        self.assertContains(resp, f'data-email-template-list-url="{reverse("email-templates")}"')
        self.assertContains(resp, 'data-email-template-submit-url="/api/v1/email-tools/templates/create"')
        self.assertContains(resp, 'data-email-template-editor-api-url="/api/v1/email-tools/templates/new/editor"')
        self.assertNotContains(resp, "initial-payload")
        self.assertContains(resp, 'data-email-template-edit-url-template="/email-tools/templates/__template_id__/"')
        self.assertContains(resp, 'data-email-template-preview-url="/api/v1/email-tools/templates/render-preview"')
        self.assertNotContains(resp, "data-email-template-delete-url=")
        self.assertContains(resp, "Loading template editor...")

    def test_template_pages_are_get_only_shells(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        template = EmailTemplate.objects.create(name="get-only-template", subject="S", content="T", html_content="<p>H</p>")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            responses = [
                self.client.post(reverse("email-templates")),
                self.client.post(reverse("email-template-create"), data={"name": "posted-to-page"}),
                self.client.post(reverse("email-template-edit", kwargs={"template_id": template.pk}), data={"name": "x"}),
            ]

        self.assertEqual([response.status_code for response in responses], [405, 405, 405])
        self.assertFalse(EmailTemplate.objects.filter(name="posted-to-page").exists())

    def test_template_edit_get_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        template = EmailTemplate.objects.create(
            name="shell-edit-template",
            description="Shell edit",
            subject="Subject",
            content="Text",
            html_content="<p>HTML</p>",
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            resp = self.client.get(reverse("email-template-edit", kwargs={"template_id": template.pk}))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-email-template-editor-root=""')
        self.assertContains(resp, f'data-email-template-delete-url="/api/v1/email-tools/templates/{template.pk}/delete"')
        self.assertContains(resp, f'data-email-template-submit-url="/api/v1/email-tools/templates/{template.pk}/edit"')
        self.assertContains(resp, f'data-email-template-editor-api-url="/api/v1/email-tools/templates/{template.pk}/editor"')
        self.assertContains(resp, "Loading template editor...")

    def test_templates_detail_api_returns_data_only_payload(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        locked_name = settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME
        locked_template = EmailTemplate.objects.create(
            name=locked_name,
            description="Locked",
            subject="Locked subject",
            content="Locked text",
            html_content="<p>Locked</p>",
        )
        unlocked = EmailTemplate.objects.create(
            name="editable-template",
            description="Editable",
            subject="Editable subject",
            content="Editable text",
            html_content="<p>Editable</p>",
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            resp = self.client.get("/api/v1/email-tools/templates/detail")

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertIn(
            {
                "id": unlocked.pk,
                "name": "editable-template",
                "description": "Editable",
                "is_locked": False,
            },
            payload["templates"],
        )
        self.assertIn(
            {
                "id": locked_template.pk,
                "name": locked_name,
                "description": "Locked",
                "is_locked": True,
            },
            payload["templates"],
        )
        self.assertNotIn("create_url", payload)
        self.assertNotIn("edit_url", payload)
        self.assertNotIn("delete_url", payload)
        self.assertNotIn("actions", payload)

    def test_template_editor_api_for_a_new_template_is_data_only(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            resp = self.client.get(reverse("api-email-template-editor-new"))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["mode"], "create")
        self.assertEqual(payload["template"], None)
        self.assertEqual(payload["compose"]["selected_template_id"], None)
        self.assertEqual(payload["compose"]["available_variables"], [])
        self.assertNotIn("back_url", payload)
        self.assertNotIn("preview_url", payload)

    def test_template_editor_api_for_an_existing_template_is_data_only(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        template = EmailTemplate.objects.create(
            name="editable-template",
            description="Editable",
            subject="Hello {{ username }}",
            content="Text body",
            html_content="<p>Hello {{ username }}</p>",
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            resp = self.client.get(reverse("api-email-template-editor", kwargs={"template_id": template.pk}))

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["mode"], "edit")
        self.assertEqual(
            payload["template"],
            {
                "id": template.pk,
                "name": "editable-template",
                "description": "Editable",
                "is_locked": False,
            },
        )
        self.assertEqual(payload["compose"]["selected_template_id"], template.pk)
        self.assertEqual(payload["compose"]["preview"]["subject"], "Hello -username-")
        self.assertNotIn("delete_url", payload)
        self.assertNotIn("list_url", payload)
        self.assertNotIn("page_title", payload)

    def _post_as(self, user: FreeIPAUser, url: str, data: dict[str, str] | None = None):
        login_as_freeipa(self.client, user.username)
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=user):
            return self.client.post(url, data=data or {})

    def test_compose_card_saves_through_the_editor_api(self) -> None:
        """Compose Save posts only the content; Save as posts a name and gets the editor's duplicate check."""
        tpl = EmailTemplate.objects.create(
            name="compose-saved",
            description="Kept",
            subject="Old",
            content="Old",
            html_content="<p>Old</p>",
        )
        content = {"subject": "New", "html_content": "<p>New</p>", "text_content": "New"}

        save_resp = self._post_as(self._reviewer(), reverse("api-email-template-edit", kwargs={"template_id": tpl.pk}), content)

        self.assertEqual(save_resp.json(), {"ok": True, "id": tpl.pk, "name": "compose-saved"})
        tpl.refresh_from_db()
        self.assertEqual((tpl.name, tpl.description, tpl.subject, tpl.html_content, tpl.content), ("compose-saved", "Kept", "New", "<p>New</p>", "New"))

        save_as_resp = self._post_as(self._reviewer(), reverse("api-email-template-create"), {"name": "compose-saved", **content})

        self.assertEqual(save_as_resp.status_code, 400)
        self.assertEqual(save_as_resp.json(), {"ok": False, "errors": {"name": ["A template with this name already exists."]}})
        self.assertEqual(EmailTemplate.objects.filter(name__startswith="compose-saved").count(), 1)

    def test_create_edit_delete_template_api(self) -> None:
        create_resp = self._post_as(
            self._reviewer(),
            reverse("api-email-template-create"),
            {
                "name": "created-1",
                "description": "Created",
                "subject": "Hello",
                "html_content": "<p>Hello</p>",
                "text_content": "Hello",
            },
        )

        self.assertEqual(create_resp.status_code, 200)
        tpl = EmailTemplate.objects.get(name="created-1")
        self.assertEqual(create_resp.json(), {"ok": True, "id": tpl.pk, "name": "created-1"})

        edit_resp = self._post_as(
            self._reviewer(),
            reverse("api-email-template-edit", kwargs={"template_id": tpl.pk}),
            {
                "name": "created-1",
                "description": "Updated",
                "subject": "Updated subj",
                "html_content": "<p>Updated</p>",
                "text_content": "Updated",
            },
        )

        self.assertEqual(edit_resp.status_code, 200)
        self.assertEqual(edit_resp.json(), {"ok": True, "id": tpl.pk, "name": "created-1"})
        tpl.refresh_from_db()
        self.assertEqual(tpl.description, "Updated")
        self.assertEqual(tpl.subject, "Updated subj")
        self.assertEqual(tpl.content, "Updated")
        self.assertEqual(tpl.html_content, "<p>Updated</p>")

        delete_resp = self._post_as(self._reviewer(), reverse("api-email-template-delete", kwargs={"template_id": tpl.pk}))

        self.assertEqual(delete_resp.status_code, 200)
        self.assertEqual(delete_resp.json(), {"ok": True})
        self.assertFalse(EmailTemplate.objects.filter(pk=tpl.pk).exists())

    def test_template_mutation_apis_reject_duplicate_names_with_field_errors(self) -> None:
        EmailTemplate.objects.create(name="taken-name", subject="S", content="T", html_content="<p>H</p>")
        other = EmailTemplate.objects.create(name="other-name", subject="S", content="T", html_content="<p>H</p>")
        data = {"name": "taken-name", "subject": "S", "html_content": "<p>H</p>", "text_content": "T"}

        create_resp = self._post_as(self._reviewer(), reverse("api-email-template-create"), data)
        edit_resp = self._post_as(
            self._reviewer(), reverse("api-email-template-edit", kwargs={"template_id": other.pk}), data
        )

        for resp in (create_resp, edit_resp):
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.json(), {"ok": False, "errors": {"name": ["A template with this name already exists."]}})
        other.refresh_from_db()
        self.assertEqual(other.name, "other-name")

    def test_template_mutation_apis_require_send_mail_permission(self) -> None:
        template = EmailTemplate.objects.create(name="guarded-template", subject="S", content="T", html_content="<p>H</p>")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        data = {"name": "guarded-template-new", "subject": "S", "html_content": "<p>H</p>", "text_content": "T"}

        responses = [
            self._post_as(alice, reverse("api-email-template-create"), data),
            self._post_as(alice, reverse("api-email-template-edit", kwargs={"template_id": template.pk}), data),
            self._post_as(alice, reverse("api-email-template-delete", kwargs={"template_id": template.pk})),
        ]

        self.assertEqual([resp.status_code for resp in responses], [403, 403, 403])
        self.assertTrue(EmailTemplate.objects.filter(pk=template.pk, name="guarded-template").exists())
        self.assertFalse(EmailTemplate.objects.filter(name="guarded-template-new").exists())

    def test_template_mutation_apis_answer_get_with_json_405(self) -> None:
        template = EmailTemplate.objects.create(name="get-template", subject="S", content="T", html_content="<p>H</p>")
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            responses = [
                self.client.get(reverse("api-email-template-create")),
                self.client.get(reverse("api-email-template-edit", kwargs={"template_id": template.pk})),
                self.client.get(reverse("api-email-template-delete", kwargs={"template_id": template.pk})),
                self.client.get(reverse("api-email-template-render-preview")),
            ]

        for resp in responses:
            self.assertEqual(resp.status_code, 405)
            self.assertEqual(resp.json(), {"ok": False, "error": "Method not allowed."})
        self.assertTrue(EmailTemplate.objects.filter(pk=template.pk).exists())

    def test_template_mutation_apis_report_missing_templates(self) -> None:
        data = {"name": "missing", "subject": "S", "html_content": "<p>H</p>", "text_content": "T"}

        edit_resp = self._post_as(self._reviewer(), reverse("api-email-template-edit", kwargs={"template_id": 987654}), data)
        delete_resp = self._post_as(self._reviewer(), reverse("api-email-template-delete", kwargs={"template_id": 987654}))

        for resp in (edit_resp, delete_resp):
            self.assertEqual(resp.status_code, 404)
            self.assertEqual(resp.json(), {"ok": False, "error": "Template not found."})

    def test_cannot_delete_template_referenced_by_settings(self) -> None:
        locked_name = settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME
        tpl, _ = EmailTemplate.objects.update_or_create(
            name=locked_name,
            defaults={
                "description": "Locked",
                "subject": "Subj",
                "content": "Text",
                "html_content": "<p>Text</p>",
            },
        )

        resp = self._post_as(self._reviewer(), reverse("api-email-template-delete", kwargs={"template_id": tpl.pk}))

        self.assertEqual(resp.status_code, 400)
        self.assertTrue(EmailTemplate.objects.filter(pk=tpl.pk).exists())
        self.assertIn("cannot be deleted", resp.json()["error"])

    def test_list_hides_delete_action_for_locked_template(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        locked_name = settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME
        tpl, _ = EmailTemplate.objects.update_or_create(
            name=locked_name,
            defaults={
                "description": "Locked",
                "subject": "Subj",
                "content": "Text",
                "html_content": "<p>Text</p>",
            },
        )

        delete_url = reverse("api-email-template-delete", kwargs={"template_id": tpl.pk})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("email-templates"))

        self.assertEqual(resp.status_code, 200)
        # Locked templates should not advertise a delete action in the UI.
        self.assertNotContains(resp, f"data-delete-url=\"{delete_url}\"")

    def test_edit_disables_name_field_for_locked_template(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        locked_name = settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME
        tpl, _ = EmailTemplate.objects.update_or_create(
            name=locked_name,
            defaults={
                "description": "Locked",
                "subject": "Subj",
                "content": "Text",
                "html_content": "<p>Text</p>",
            },
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("api-email-template-editor", kwargs={"template_id": tpl.pk}))

        self.assertEqual(resp.status_code, 200)
        name_field = next(field for field in resp.json()["form"]["fields"] if field["name"] == "name")
        self.assertTrue(name_field["disabled"])

    def test_cannot_rename_template_referenced_by_settings(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        locked_name = settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME
        tpl, _ = EmailTemplate.objects.update_or_create(
            name=locked_name,
            defaults={
                "description": "Locked",
                "subject": "Subj",
                "content": "Text",
                "html_content": "<p>Text</p>",
            },
        )

        resp = self._post_as(
            reviewer,
            reverse("api-email-template-edit", kwargs={"template_id": tpl.pk}),
            {
                "name": f"{locked_name}-renamed",
                "description": "Locked",
                "subject": "Subj",
                "html_content": "<p>Text</p>",
                "text_content": "Text",
            },
        )

        self.assertEqual(resp.status_code, 400)
        tpl.refresh_from_db()
        self.assertEqual(tpl.name, locked_name)
        self.assertIn("cannot be renamed", resp.json()["errors"]["name"][0])

    def test_cannot_delete_template_referenced_by_membership_type(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        tpl = EmailTemplate.objects.create(
            name="membership-acceptance-locked",
            description="Locked",
            subject="Subj",
            content="Text",
            html_content="<p>Text</p>",
        )

        MembershipType.objects.update_or_create(
            code="individual_acceptance_locked",
            defaults={
                "name": "Individual",
                "votes": 1,
                "group_cn": "",  # not relevant for this test
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
                "acceptance_template": tpl,
            },
        )

        resp = self._post_as(reviewer, reverse("api-email-template-delete", kwargs={"template_id": tpl.pk}))

        self.assertEqual(resp.status_code, 400)
        self.assertTrue(EmailTemplate.objects.filter(pk=tpl.pk).exists())
        self.assertIn("cannot be deleted", resp.json()["error"])

    def test_cannot_rename_template_referenced_by_membership_type(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        tpl = EmailTemplate.objects.create(
            name="membership-acceptance-locked-rename",
            description="Locked",
            subject="Subj",
            content="Text",
            html_content="<p>Text</p>",
        )

        MembershipType.objects.update_or_create(
            code="individual_acceptance_locked_rename",
            defaults={
                "name": "Individual",
                "votes": 1,
                "group_cn": "",
                "category_id": "individual",
                "sort_order": 0,
                "enabled": True,
                "acceptance_template": tpl,
            },
        )

        resp = self._post_as(
            reviewer,
            reverse("api-email-template-edit", kwargs={"template_id": tpl.pk}),
            {
                "name": "membership-acceptance-locked-rename-new",
                "description": "Locked",
                "subject": "Subj",
                "html_content": "<p>Text</p>",
                "text_content": "Text",
            },
        )

        self.assertEqual(resp.status_code, 400)
        tpl.refresh_from_db()
        self.assertEqual(tpl.name, "membership-acceptance-locked-rename")
        self.assertIn("cannot be renamed", resp.json()["errors"]["name"][0])

    def test_create_allows_long_subject(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        too_long_subject = "Action required: more information needed for your membership application"

        resp = self._post_as(
            reviewer,
            reverse("api-email-template-create"),
            {
                "name": "created-long-subject",
                "description": "Created",
                "subject": too_long_subject,
                "html_content": "<p>Hello</p>",
                "text_content": "Hello",
            },
        )

        self.assertEqual(resp.status_code, 200)
        tpl = EmailTemplate.objects.get(name="created-long-subject")
        self.assertEqual(tpl.subject, too_long_subject)

    def test_create_rejects_newline_subject(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        resp = self._post_as(
            reviewer,
            reverse("api-email-template-create"),
            {
                "name": "created-newline-subject",
                "description": "Created",
                "subject": "Action required:\nmore information needed",
                "html_content": "<p>Hello</p>",
                "text_content": "Hello",
            },
        )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json(), {"ok": False, "errors": {"subject": ["Email subjects cannot contain line breaks."]}})
        self.assertFalse(EmailTemplate.objects.filter(name="created-newline-subject").exists())

    def test_save_as_allows_long_subject(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        too_long_subject = "Action required: more information needed for your membership application"

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-email-template-create"),
                data={
                    "name": "saved-as-long-subject",
                    "subject": too_long_subject,
                    "html_content": "<p>Hello</p>",
                    "text_content": "Hello",
                },
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload.get("ok"), True)
        self.assertEqual(payload.get("name"), "saved-as-long-subject")

        from post_office.models import EmailTemplate

        tpl = EmailTemplate.objects.get(name="saved-as-long-subject")
        self.assertEqual(tpl.subject, too_long_subject)

    def test_compose_save_rejects_newline_subject(self) -> None:
        tpl = EmailTemplate.objects.create(
            name="saved-newline-subject",
            description="Saved",
            subject="Subj",
            content="Text",
            html_content="<p>Hello</p>",
        )

        save_resp = self._post_as(
            self._reviewer(),
            reverse("api-email-template-edit", kwargs={"template_id": tpl.pk}),
            {"subject": "Action required:\r\nmore information needed", "html_content": "<p>Hello</p>", "text_content": "Hello"},
        )

        self.assertEqual(save_resp.status_code, 400)
        self.assertEqual(save_resp.json(), {"ok": False, "errors": {"subject": ["Email subjects cannot contain line breaks."]}})
        tpl.refresh_from_db()
        self.assertEqual(tpl.subject, "Subj")

    def test_template_render_preview_endpoint(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-email-template-render-preview"),
                data={
                    "subject": "Hi {{ name }}",
                    "html_content": "<p>{{ name }}</p>",
                    "text_content": "{{ name }}",
                },
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["subject"], "Hi -name-")
        self.assertEqual(payload["html"], "<p>-name-</p>")
        self.assertEqual(payload["text"], "-name-")

    def test_template_render_preview_endpoint_preserves_literal_subject_apostrophes_and_unicode(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-email-template-render-preview"),
                data={
                    "subject": "Who's ready for cafe? ☕",
                    "html_content": "<p>Preview</p>",
                    "text_content": "Preview",
                },
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["subject"], "Who's ready for cafe? ☕")
        self.assertNotEqual(payload["subject"], "Who&#x27;s ready for cafe? ☕")

    def test_template_render_preview_endpoint_rewrites_inline_image_tag_to_url(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        image_url = "http://localhost:9000/astra-media/mail-images/logo.png"
        html = (
            "{% load post_office %}\n"
            "<p><em>The AlmaLinux Team</em></p>\n"
            f"<img src=\"{{% inline_image '{image_url}' %}}\" />\n"
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.post(
                reverse("api-email-template-render-preview"),
                data={
                    "subject": "Hello",
                    "html_content": html,
                    "text_content": "Plain text",
                },
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertIn(image_url, payload.get("html", ""))
        self.assertNotIn("{% inline_image", payload.get("html", ""))

    def test_edit_page_uses_local_codemirror_assets(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        tpl = EmailTemplate.objects.create(
            name="t-1",
            description="First",
            subject="Subj",
            content="Text",
            html_content="<p>Hi</p>",
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=reviewer):
            resp = self.client.get(reverse("email-template-edit", kwargs={"template_id": tpl.pk}))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'href="/static/core/vendor/codemirror/codemirror.min.css"')
        self.assertContains(resp, 'href="/static/core/vendor/codemirror/mdn-like.min.css"')
        self.assertContains(resp, 'src="/static/core/vendor/codemirror/codemirror.min.js"')
        self.assertContains(resp, 'src="/static/core/vendor/codemirror/xml.min.js"')
        self.assertContains(resp, 'src="/static/core/vendor/codemirror/javascript.min.js"')
        self.assertContains(resp, 'src="/static/core/vendor/codemirror/css.min.js"')
        self.assertContains(resp, 'src="/static/core/vendor/codemirror/htmlmixed.min.js"')
        self.assertContains(resp, 'src="/static/core/vendor/codemirror/overlay.min.js"')
        self.assertNotContains(resp, "cdnjs.cloudflare.com/ajax/libs/codemirror")
