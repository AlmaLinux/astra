import io
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant
from core.permissions import ASTRA_ADD_SEND_MAIL, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.tests.utils_test_data import grant_permission, login_as_freeipa, patch_freeipa_users

_LOGO_URL = "http://localhost:9000/astra-media/mail-images/logo.png"

# Minimal valid 1x1 PNG for MIME type detection in inline-image rendering.
_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\x0bIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

_LAYOUT_HTML = (
    "<html><head><style>.content p { color: #123456; }</style></head><body>"
    "<table><tr><td>LAYOUT-HEADER</td></tr>"
    '<tr><td class="content">{% block content %}{% endblock %}</td></tr></table>'
    "</body></html>"
)

_CHILD_HTML = '{% extends "email-layout" %}{% block content %}<p>Hi {{ name }}</p>{% endblock %}'


def _set_layout(html_content: str) -> None:
    from core.templated_email import EMAIL_LAYOUT_TEMPLATE_NAME

    EmailTemplate.objects.update_or_create(
        name=EMAIL_LAYOUT_TEMPLATE_NAME,
        defaults={"subject": "", "content": "", "html_content": html_content},
    )


class EmailLayoutRenderingTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        _set_layout(_LAYOUT_HTML)

    def test_preview_renders_child_inside_layout_with_inlined_styles(self) -> None:
        from core.templated_email import render_templated_email_preview

        rendered = render_templated_email_preview(
            subject="Subject",
            html_content=_CHILD_HTML,
            text_content="Hi {{ name }}",
            context={"name": "Alice"},
        )

        self.assertIn("LAYOUT-HEADER", rendered["html"])
        self.assertIn('<p style="color: #123456;">Hi Alice</p>', rendered["html"])
        self.assertEqual(rendered["text"], "Hi Alice")

    def test_only_styles_that_cannot_be_inlined_stay_in_the_style_tag(self) -> None:
        from core.templated_email import render_templated_email_preview

        _set_layout(
            _LAYOUT_HTML.replace(
                "</style>",
                ".content a:hover { color: #654321; } @media (max-width: 620px) { .content { padding: 0 !important; } }"
                '</style><link rel="stylesheet" href="https://x.example/remote.css">',
            )
        )

        html = render_templated_email_preview(subject="", html_content=_CHILD_HTML, text_content="", context={})["html"]

        # Mail clients apply these themselves.
        self.assertIn("@media (max-width: 620px)", html)
        self.assertIn("a:hover", html)
        # On the elements already; repeating it would only grow every email.
        self.assertEqual(html.count("#123456"), 1)
        self.assertNotIn("remote.css", html)

    def test_layout_edits_apply_to_next_render(self) -> None:
        from core.templated_email import render_templated_email_preview

        render_templated_email_preview(subject="", html_content=_CHILD_HTML, text_content="", context={})
        _set_layout(_LAYOUT_HTML.replace("LAYOUT-HEADER", "NEW-HEADER"))

        rendered = render_templated_email_preview(subject="", html_content=_CHILD_HTML, text_content="", context={})

        self.assertIn("NEW-HEADER", rendered["html"])

    def test_queue_composed_email_sends_child_inside_layout_with_inlined_styles(self) -> None:
        from core.templated_email import queue_composed_email

        email = queue_composed_email(
            recipients=["alice@example.com"],
            sender="noreply@example.com",
            subject_source="Hello",
            text_source="Hi {{ name }}",
            html_source=_CHILD_HTML,
            context={"name": "Alice"},
            commit=False,
        )

        self.assertIn("LAYOUT-HEADER", email.html_message)
        self.assertIn('<p style="color: #123456;">Hi Alice</p>', email.html_message)

    def test_templated_email_is_delivered_as_rendered(self) -> None:
        """post_office re-renders the raw template at delivery when an Email has both
        `template` and `context`, which would drop staged images, inlined CSS and
        system context; delivery must use the stored rendering."""
        from core.templated_email import bulk_save_emails, queue_templated_email

        EmailTemplate.objects.create(name="layout-child", subject="Hello", content="Hi", html_content=_CHILD_HTML)
        email = queue_templated_email(
            recipients=["alice@example.com"],
            sender="noreply@example.com",
            template_name="layout-child",
            context={"name": "Alice"},
            commit=False,
        )
        with patch("post_office.models.Email.dispatch"):
            bulk_save_emails([email])

        delivered_html = email.email_message().alternatives[0].content
        self.assertEqual(delivered_html, email.html_message)
        self.assertEqual(email.context["template_name"], "layout-child")

    def test_queue_composed_email_leaves_fragments_without_styles_untouched(self) -> None:
        from core.templated_email import queue_composed_email

        email = queue_composed_email(
            recipients=["alice@example.com"],
            sender="noreply@example.com",
            subject_source="Hello",
            text_source="Hi",
            html_source="<p>Hi {{ name }}</p>",
            context={"name": "Alice"},
            commit=False,
        )

        self.assertEqual(email.html_message, "<p>Hi Alice</p>")


@override_settings(AWS_STORAGE_BUCKET_NAME="astra-media")
class EmailLayoutInlineImageTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        _set_layout(
            "{% load post_office %}"
            f"<img src=\"{{% inline_image '{_LOGO_URL}' %}}\" />"
            "{% block content %}{% endblock %}"
        )

    def test_sending_embeds_layout_inline_image(self) -> None:
        from core.templated_email import queue_composed_email

        with (
            patch("core.templated_email.default_storage.open", return_value=io.BytesIO(_PNG_BYTES)),
            patch("post_office.models.Email.dispatch"),
        ):
            email = queue_composed_email(
                recipients=["alice@example.com"],
                sender="noreply@example.com",
                subject_source="Hello",
                text_source="Hi",
                html_source=_CHILD_HTML,
                context={"name": "Alice"},
            )

        self.assertIn('src="cid:', email.html_message)
        image_parts = [part for part in email.email_message().message().walk() if part.get_content_maintype() == "image"]
        self.assertEqual([part.get_payload(decode=True) for part in image_parts], [_PNG_BYTES])

    def test_failed_send_does_not_leak_staging_into_later_renders(self) -> None:
        from core.templated_email import queue_composed_email, render_templated_email_preview

        with (
            patch("core.templated_email.default_storage.open", return_value=io.BytesIO(_PNG_BYTES)),
            patch("core.templated_email.bulk_save_emails", side_effect=RuntimeError("db down")),
            self.assertRaises(RuntimeError),
        ):
            queue_composed_email(
                recipients=["alice@example.com"],
                sender="noreply@example.com",
                subject_source="Hello",
                text_source="Hi",
                html_source=_CHILD_HTML,
                context={},
            )

        rendered = render_templated_email_preview(subject="", html_content=_CHILD_HTML, text_content="", context={})
        self.assertIn(f'src="{_LOGO_URL}"', rendered["html"])


class EmailTemplateSaveValidationTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        _set_layout(_LAYOUT_HTML)
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        # The layout is a system template.
        grant_permission("reviewer", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)
        login_as_freeipa(self.client, "reviewer")
        self.reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )

    def _save_json(self, *, template: EmailTemplate, html_content: str, text_content: str = "Hi") -> str:
        """A compose card's Save of the content only; returns the form-wide error it was refused with."""
        with patch_freeipa_users(self.reviewer):
            resp = self.client.post(
                reverse("api-email-template-edit", kwargs={"template_id": template.pk}),
                data={"subject": "Subject", "html_content": html_content, "text_content": text_content},
            )
        self.assertEqual(resp.status_code, 400)
        return " ".join(resp.json()["errors"]["__all__"])

    def test_editor_form_rejects_template_syntax_error(self) -> None:
        with patch_freeipa_users(self.reviewer):
            resp = self.client.post(
                reverse("api-email-template-create"),
                data={
                    "name": "broken-syntax",
                    "subject": "Subject",
                    "html_content": "<p>{% if %}</p>",
                    "text_content": "Hi",
                },
            )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("Template error", resp.json()["errors"]["__all__"][0])
        self.assertFalse(EmailTemplate.objects.filter(name="broken-syntax").exists())

    def test_editor_form_saves_valid_child_template(self) -> None:
        with patch_freeipa_users(self.reviewer):
            self.client.post(
                reverse("api-email-template-create"),
                data={
                    "name": "valid-child",
                    "subject": "Subject",
                    "html_content": _CHILD_HTML,
                    "text_content": "Hi {{ name }}",
                },
            )

        self.assertTrue(EmailTemplate.objects.filter(name="valid-child").exists())

    def test_json_save_rejects_unknown_parent(self) -> None:
        tpl = EmailTemplate.objects.create(name="child", subject="S", content="Hi", html_content="<p>Hi</p>")

        error = self._save_json(
            template=tpl,
            html_content='{% extends "no-such-layout" %}{% block content %}x{% endblock %}',
        )

        self.assertIn("no-such-layout", error)
        tpl.refresh_from_db()
        self.assertEqual(tpl.html_content, "<p>Hi</p>")

    def test_json_save_rejects_layout_without_content_block(self) -> None:
        from core.templated_email import EMAIL_LAYOUT_TEMPLATE_NAME

        layout = EmailTemplate.objects.get(name=EMAIL_LAYOUT_TEMPLATE_NAME)

        error = self._save_json(template=layout, html_content="<html><body>No slot</body></html>", text_content="")

        self.assertIn("{% block content %}", error)
        layout.refresh_from_db()
        self.assertEqual(layout.html_content, _LAYOUT_HTML)

    def test_json_save_rejects_extends_in_plain_text(self) -> None:
        tpl = EmailTemplate.objects.create(name="child", subject="S", content="Hi", html_content="<p>Hi</p>")

        error = self._save_json(template=tpl, html_content=_CHILD_HTML, text_content=_CHILD_HTML)

        self.assertIn("plain-text", error)

    def test_new_template_starts_from_layout(self) -> None:
        with patch_freeipa_users(self.reviewer):
            resp = self.client.get(reverse("api-email-template-editor-new"))

        fields = {field["name"]: field for field in resp.json()["form"]["fields"]}
        self.assertTrue(fields["html_content"]["value"].startswith('{% extends "email-layout" %}'))

    def test_send_mail_does_not_offer_layout(self) -> None:
        with (
            patch_freeipa_users(self.reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail"))

        templates = resp.json()["templates"]
        self.assertNotIn("email-layout", [template["name"] for template in templates])

    def test_send_mail_does_not_prefill_layout_from_query_param(self) -> None:
        with (
            patch_freeipa_users(self.reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=manual&to=jim@example.com&template=email-layout")

        self.assertEqual(resp.json()["load_errors"], [{"code": "template_not_found", "value": "email-layout"}])
        self.assertIsNone(resp.json()["compose"]["selected_template_id"])
        message = next(field for field in resp.json()["form"]["fields"] if field["name"] == "html_content")
        self.assertNotIn("LAYOUT-HEADER", message["value"])

    def test_layout_cannot_be_deleted(self) -> None:
        from core.templated_email import EMAIL_LAYOUT_TEMPLATE_NAME

        layout = EmailTemplate.objects.get(name=EMAIL_LAYOUT_TEMPLATE_NAME)

        with patch_freeipa_users(self.reviewer):
            resp = self.client.post(reverse("api-email-template-delete", kwargs={"template_id": layout.pk}))

        self.assertEqual(resp.status_code, 400)

        self.assertTrue(EmailTemplate.objects.filter(pk=layout.pk).exists())
