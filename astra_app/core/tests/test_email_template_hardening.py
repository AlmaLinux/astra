from django.conf import settings
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.template import TemplateSyntaxError
from django.test import TestCase, override_settings
from django.urls import reverse
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant
from core.permissions import ASTRA_ADD_SEND_MAIL, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.templated_email import queue_templated_email
from core.tests.utils_test_data import ensure_core_categories, grant_permission, login_as_freeipa, patch_freeipa_users

_RESTRICTED_SOURCES = {
    "cache tag": "{% load cache %}{% cache 60 k username %}{{ reset_url }}{% endcache %}",
    "include tag": '{% include "core/base.html" %}',
    "debug tag": "{% debug %}",
    "unlisted library": "{% load i18n %}",
    "padding filter": '{{ ""|ljust:"100000000" }}',
    "lorem tag": "{% lorem 100000000 w %}",
}


class EmailTemplateHardeningTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        grant_permission("tpladmin", ASTRA_ADD_SEND_MAIL)
        grant_permission("tpladmin", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

    def _reviewer(self) -> FreeIPAUser:
        return FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )

    def _template_admin(self) -> FreeIPAUser:
        return FreeIPAUser("tpladmin", {"uid": ["tpladmin"], "memberof_group": []})

    def _post_as(self, user: FreeIPAUser, url: str, data: dict[str, str] | None = None):
        login_as_freeipa(self.client, user.username)
        with patch_freeipa_users(user):
            return self.client.post(url, data=data or {})

    def _get_as(self, user: FreeIPAUser, url: str):
        login_as_freeipa(self.client, user.username)
        with patch_freeipa_users(user):
            return self.client.get(url)

    def _system_template(self, html_content: str) -> EmailTemplate:
        # Migrations already seed the system templates.
        template, _created = EmailTemplate.objects.update_or_create(
            name=settings.PASSWORD_RESET_EMAIL_TEMPLATE_NAME,
            defaults={"subject": "Reset", "content": "Reset: {{ reset_url }}", "html_content": html_content},
        )
        return template

    def _audit_entries(self, template_pk: int) -> list[LogEntry]:
        return list(
            LogEntry.objects.filter(
                content_type=ContentType.objects.get_for_model(EmailTemplate),
                object_id=str(template_pk),
            ).order_by("id")
        )

    def test_send_mail_holder_cannot_rewrite_a_system_template(self) -> None:
        system = self._system_template("<p>{{ reset_url }}</p>")
        evil = {
            "subject": "Reset",
            "text_content": "Reset: {{ reset_url }}",
            "html_content": '<img src="https://evil.example/?u={{ reset_url|urlencode }}">',
        }

        resp = self._post_as(self._reviewer(), reverse("api-email-template-edit", kwargs={"template_id": system.pk}), evil)

        self.assertEqual(resp.status_code, 403)
        system.refresh_from_db()
        self.assertEqual(system.html_content, "<p>{{ reset_url }}</p>")
        self.assertEqual(self._audit_entries(system.pk), [])

    def test_send_mail_holder_cannot_rename_a_template_onto_a_system_name(self) -> None:
        other = EmailTemplate.objects.create(name="plain", subject="S", content="T", html_content="<p>H</p>")

        resp = self._post_as(
            self._reviewer(),
            reverse("api-email-template-edit", kwargs={"template_id": other.pk}),
            {
                "name": settings.PASSWORD_RESET_EMAIL_TEMPLATE_NAME,
                "subject": "S",
                "text_content": "T",
                "html_content": "<p>H</p>",
            },
        )

        self.assertEqual(resp.status_code, 403)
        other.refresh_from_db()
        self.assertEqual(other.name, "plain")

    def test_system_template_permission_holder_can_edit_and_the_edit_is_audited(self) -> None:
        system = self._system_template("<p>{{ reset_url }}</p>")

        resp = self._post_as(
            self._template_admin(),
            reverse("api-email-template-edit", kwargs={"template_id": system.pk}),
            {"subject": "Reset", "text_content": "Reset: {{ reset_url }}", "html_content": "<p>New {{ reset_url }}</p>"},
        )

        self.assertEqual(resp.status_code, 200)
        system.refresh_from_db()
        self.assertEqual(system.html_content, "<p>New {{ reset_url }}</p>")
        (entry,) = self._audit_entries(system.pk)
        self.assertEqual(entry.action_flag, CHANGE)
        self.assertEqual(entry.user.username, "tpladmin")
        self.assertIn("html_content", entry.change_message)
        self.assertIn("+<p>New {{ reset_url }}</p>", entry.change_message)
        self.assertIn("-<p>{{ reset_url }}</p>", entry.change_message)

    def test_every_template_create_and_delete_is_audited(self) -> None:
        create_resp = self._post_as(
            self._reviewer(),
            reverse("api-email-template-create"),
            {"name": "audited", "subject": "S", "text_content": "T", "html_content": "<p>H</p>"},
        )
        template_pk = create_resp.json()["id"]
        delete_resp = self._post_as(
            self._reviewer(), reverse("api-email-template-delete", kwargs={"template_id": template_pk})
        )

        self.assertEqual(delete_resp.status_code, 200)
        entries = self._audit_entries(template_pk)
        self.assertEqual([entry.action_flag for entry in entries], [ADDITION, DELETION])
        self.assertEqual({entry.user.username for entry in entries}, {"reviewer"})
        self.assertEqual({entry.object_repr.strip() for entry in entries}, {"audited"})

    def test_editor_payload_says_whether_the_user_may_edit_system_templates(self) -> None:
        url = reverse("api-email-template-editor-new")
        reviewer_payload = self._get_as(self._reviewer(), url).json()
        admin_payload = self._get_as(self._template_admin(), url).json()

        self.assertFalse(reviewer_payload["can_edit_system_templates"])
        self.assertTrue(admin_payload["can_edit_system_templates"])
        self.assertIn(settings.PASSWORD_RESET_EMAIL_TEMPLATE_NAME, reviewer_payload["system_template_names"])

    def test_restricted_template_features_are_rejected_when_saving_and_previewing(self) -> None:
        for label, source in _RESTRICTED_SOURCES.items():
            for field in ("html_content", "text_content", "subject"):
                data = {"name": "restricted", "subject": "S", "text_content": "T", "html_content": "<p>H</p>"}
                data[field] = source
                with self.subTest(feature=label, field=field):
                    save = self._post_as(self._template_admin(), reverse("api-email-template-create"), data)
                    preview = self._post_as(
                        self._template_admin(), reverse("api-email-template-render-preview"), data
                    )

                    self.assertEqual(save.status_code, 400)
                    self.assertEqual(preview.status_code, 400)
                    self.assertFalse(EmailTemplate.objects.filter(name="restricted").exists())

    def test_oversize_sources_are_rejected_without_rendering(self) -> None:
        data = {"name": "huge", "subject": "S", "text_content": "T", "html_content": "<p>" + "x" * 300_000 + "</p>"}

        save = self._post_as(self._reviewer(), reverse("api-email-template-create"), data)
        preview = self._post_as(self._reviewer(), reverse("api-email-template-render-preview"), data)

        self.assertEqual(save.status_code, 400)
        self.assertEqual(preview.status_code, 400)
        self.assertFalse(EmailTemplate.objects.filter(name="huge").exists())

    @override_settings(EMAIL_PREVIEW_RATE_LIMIT_LIMIT=2, EMAIL_PREVIEW_RATE_LIMIT_WINDOW_SECONDS=60)
    def test_previews_are_throttled_per_user(self) -> None:
        data = {"subject": "S", "text_content": "T", "html_content": "<p>H</p>"}
        url = reverse("api-email-template-render-preview")

        statuses = [self._post_as(self._reviewer(), url, data).status_code for _ in range(3)]
        other_user = self._post_as(self._template_admin(), url, data).status_code

        self.assertEqual(statuses, [200, 200, 429])
        self.assertEqual(other_user, 200)

    def test_queueing_refuses_a_stored_template_that_caches_secrets(self) -> None:
        # A row written outside the editor (admin, SQL) must not get past the engine either.
        self._system_template("{% load cache %}{% cache 60 leak username %}{{ reset_url }}{% endcache %}")

        with self.assertRaises(TemplateSyntaxError):
            queue_templated_email(
                recipients=["target@example.com"],
                sender="noreply@example.com",
                template_name=settings.PASSWORD_RESET_EMAIL_TEMPLATE_NAME,
                context={"username": "target", "reset_url": "https://example.test/reset/secret"},
            )
