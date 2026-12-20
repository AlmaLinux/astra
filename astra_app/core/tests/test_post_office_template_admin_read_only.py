from django.test import TestCase
from django.urls import reverse
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import ensure_core_categories, login_as_freeipa, patch_freeipa_users


class PostOfficeTemplateAdminReadOnlyTests(TestCase):
    """Templates are saved only through the editor API, which holds the permission and tracking checks."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self.template = EmailTemplate.objects.create(
            name="admin-readonly-probe", subject="Subject", content="Text", html_content="<p>Original</p>"
        )
        self.admin_user = FreeIPAUser(
            "alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": ["admins"]}
        )
        login_as_freeipa(self.client, "alice")

    def test_the_admin_cannot_add_change_or_delete_templates(self) -> None:
        change_url = reverse("admin:post_office_emailtemplate_change", args=[self.template.pk])
        with patch_freeipa_users(self.admin_user):
            responses = {
                "add page": self.client.get(reverse("admin:post_office_emailtemplate_add")),
                "add": self.client.post(
                    reverse("admin:post_office_emailtemplate_add"),
                    {"name": "created-in-admin", "subject": "S", "html_content": '<img src="https://x/">'},
                ),
                "change": self.client.post(
                    change_url,
                    {"name": self.template.name, "subject": "Subject", "html_content": '<img src="https://x/">'},
                ),
                "delete": self.client.post(
                    reverse("admin:post_office_emailtemplate_delete", args=[self.template.pk]), {"post": "yes"}
                ),
            }

        for label, response in responses.items():
            with self.subTest(label):
                self.assertEqual(response.status_code, 403)
        self.template.refresh_from_db()
        self.assertEqual(self.template.html_content, "<p>Original</p>")
        self.assertFalse(EmailTemplate.objects.filter(name="created-in-admin").exists())

    def test_the_admin_can_still_view_templates(self) -> None:
        with patch_freeipa_users(self.admin_user):
            changelist = self.client.get(reverse("admin:post_office_emailtemplate_changelist"))
            detail = self.client.get(reverse("admin:post_office_emailtemplate_change", args=[self.template.pk]))

        self.assertEqual(changelist.status_code, 200)
        self.assertEqual(detail.status_code, 200)
