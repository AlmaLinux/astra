from typing import override
from unittest.mock import patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from post_office.models import EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipType
from core.permissions import ASTRA_ADD_SEND_MAIL, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.tests.utils_test_data import (
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)


class _MailToolsTestCase(TestCase):
    @override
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
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.all", return_value=[]))
        self.enterContext(patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]))

    def _as(self, username: str, *others: FreeIPAUser) -> None:
        groups = [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP] if username == "reviewer" else []
        login_as_freeipa(self.client, username)
        self.enterContext(patch_freeipa_users(make_freeipa_user(username, groups=groups), *others))


class ProtectedApprovalTemplateTests(_MailToolsTestCase):
    """A membership type's approval mail is one Astra sends by itself."""

    @override
    def setUp(self) -> None:
        super().setUp()
        self.template = EmailTemplate.objects.create(
            name="approved-for-mirrors", subject="Approved", content="Welcome", html_content="<p>Welcome</p>"
        )
        self.membership_type, _created = MembershipType.objects.update_or_create(
            code="mirror",
            defaults={"name": "Mirror", "category_id": "mirror", "acceptance_template": self.template},
        )

    def _save(self, **data: str):
        return self.client.post(
            reverse("api-email-template-edit", kwargs={"template_id": self.template.pk}),
            {"subject": "Changed", "text_content": "Changed", "html_content": "<p>Changed</p>", **data},
        )

    def test_send_mail_alone_cannot_change_it(self) -> None:
        self._as("reviewer")

        for data in ({}, {"name": "renamed"}):
            with self.subTest(data=data):
                response = self._save(**data)

                self.assertEqual(response.status_code, 403)
        self.template.refresh_from_db()
        self.assertEqual(self.template.subject, "Approved")

    def test_the_system_template_permission_changes_it(self) -> None:
        self._as("tpladmin")

        self.assertEqual(self._save().status_code, 200)

        self.template.refresh_from_db()
        self.assertEqual(self.template.subject, "Changed")

    def test_the_editor_is_told_that_it_is_protected(self) -> None:
        self._as("reviewer")

        payload = self.client.get(
            reverse("api-email-template-editor", kwargs={"template_id": self.template.pk})
        ).json()

        self.assertIn("approved-for-mirrors", payload["system_template_names"])

    def test_the_content_says_what_the_template_is_used_for(self) -> None:
        self._as("reviewer")
        unused = EmailTemplate.objects.create(name="newsletter", subject="News")
        standard = EmailTemplate.objects.get(name=settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME)

        for template, expected in (
            (self.template, {"protected": True, "can_change": False, "membership_types": ["Mirror"], "purpose": None}),
            (standard, {"protected": True, "can_change": False, "membership_types": [], "purpose": "rejected"}),
            (unused, {"protected": False, "can_change": True, "membership_types": [], "purpose": None}),
        ):
            with self.subTest(template=template.name):
                payload = self.client.get(
                    reverse("api-email-template-content", kwargs={"template_id": template.pk})
                ).json()

                self.assertEqual(payload["uses"], expected)


class RecipientCheckTests(_MailToolsTestCase):
    def _load_csv(self, content: bytes) -> dict[str, object]:
        response = self.client.post(
            reverse("api-send-mail-recipients"),
            {"recipient_mode": "csv", "csv_file": SimpleUploadedFile("r.csv", content, "text/csv")},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["recipient_preview"]

    def test_csv_rows_that_cannot_be_mailed_are_left_out_and_named(self) -> None:
        self._as("reviewer")

        preview = self._load_csv(
            b"Email,Name\nann@example.com,Ann\n\nnot-an-address,Bo\n,Cy\nben@example.com,Ben\n"
        )

        self.assertEqual(preview["recipient_count"], 2)
        # Rows as a spreadsheet numbers them, the header being row 1.
        self.assertEqual(
            preview["left_out"],
            [
                {"row": 4, "username": None, "address": "not-an-address"},
                {"row": 5, "username": None, "address": ""},
            ],
        )
        self.assertEqual(
            preview["recipients"],
            [
                {"email": "ann@example.com", "name": "Ann", "username": ""},
                {"email": "ben@example.com", "name": "Ben", "username": ""},
            ],
        )

    def test_a_typed_address_that_cannot_be_mailed_leaves_out_only_itself(self) -> None:
        self._as("reviewer")

        response = self.client.post(
            reverse("api-send-mail-recipients"),
            {"recipient_mode": "manual", "manual_to": "ann@example.com; not-an-address, ben@example.com"},
        )

        self.assertEqual(response.status_code, 200, response.json())
        preview = response.json()["recipient_preview"]
        self.assertEqual(preview["recipient_count"], 2)
        self.assertEqual(preview["left_out"], [{"row": None, "username": None, "address": "not-an-address"}])

    def test_addresses_listed_twice_are_named_and_still_get_both_mails(self) -> None:
        self._as("reviewer")

        csv_preview = self._load_csv(b"Email\nann@example.com\nben@example.com\nANN@example.com\n")
        manual_preview = self.client.post(
            reverse("api-send-mail-recipients"),
            {"recipient_mode": "manual", "manual_to": "ann@example.com, ann@example.com"},
        ).json()["recipient_preview"]

        self.assertEqual(csv_preview["recipient_count"], 3)
        self.assertEqual(csv_preview["duplicates"], [{"address": "ann@example.com", "rows": [2, 4], "count": 2}])
        self.assertEqual(manual_preview["recipient_count"], 2)
        self.assertEqual(manual_preview["duplicates"], [{"address": "ann@example.com", "rows": [], "count": 2}])

    def test_group_members_without_a_usable_address_are_left_out_and_named(self) -> None:
        self._as(
            "reviewer",
            make_freeipa_user("ann", email="ann@example.com"),
            make_freeipa_user("bo", email="not-an-address"),
            make_freeipa_user("cy", email=""),
        )

        class _Group:
            cn = "infra"

            def member_usernames_recursive(self) -> set[str]:
                return {"ann", "bo", "cy"}

        with patch("core.freeipa.group.FreeIPAGroup.get", return_value=_Group()):
            preview = self.client.post(
                reverse("api-send-mail-recipients"), {"recipient_mode": "group", "group_cn": "infra"}
            ).json()["recipient_preview"]

        self.assertEqual(preview["recipient_count"], 1)
        self.assertEqual(
            preview["left_out"],
            [
                {"row": None, "username": "bo", "address": "not-an-address"},
                {"row": None, "username": "cy", "address": ""},
            ],
        )
        self.assertEqual([recipient["username"] for recipient in preview["recipients"]], ["ann"])


class EmailCheckTests(_MailToolsTestCase):
    """What the Send Mail preview says is wrong with the message for the loaded recipients."""

    @override
    def setUp(self) -> None:
        super().setUp()
        self._as("reviewer")
        response = self.client.post(
            reverse("api-send-mail-recipients"),
            {
                "recipient_mode": "csv",
                "csv_file": SimpleUploadedFile(
                    "r.csv", b"Email,Full name,Phone\na@example.com,Ann,1\nb@example.com,Bo,\n", "text/csv"
                ),
            },
        )
        self.assertEqual(response.status_code, 200)

    def _check(self, *, subject: str = "", html: str = "", text: str = ""):
        response = self.client.post(
            reverse("api-send-mail-render-preview"),
            {"subject": subject, "html_content": html, "text_content": text},
        )
        return response, response.json()["check"]

    def test_variables_nobody_has_are_named_in_every_part(self) -> None:
        for part, source, name in (
            ("subject", "Hello {{ fulname }}", "fulname"),
            ("html", "<p>{{ fulname|upper }}</p>", "fulname"),
            ("html", "{% if email %}{{ fulname }}{% else %}-{% endif %}", "fulname"),
            ("text", "{% if fulname %}Hello {{ fulname }}{% endif %}", "fulname"),
        ):
            with self.subTest(source=source):
                response, check = self._check(**{part: source})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(check["unknown_variables"], [{"name": name, "suggestion": "full_name"}])

    def test_a_misspelling_in_a_loop_is_named_but_not_the_loop_variable(self) -> None:
        _response, check = self._check(text="{% for row in rows %}{{ row }} {{ fulname }}{% endfor %}")

        self.assertEqual(
            check["unknown_variables"],
            [{"name": "fulname", "suggestion": "full_name"}, {"name": "rows", "suggestion": None}],
        )

    def test_template_names_and_optional_values_are_not_mistakes(self) -> None:
        # The seeded layout's logo is not in the test storage.
        EmailTemplate.objects.create(name="plain-layout", html_content="{% block content %}{% endblock %}")

        _response, check = self._check(
            html=(
                '{% extends "plain-layout" %}{% block content %}'
                "{% with who=full_name %}{{ who }}{% endwith %}"
                "{% if rows %}{% for row in rows %}{{ forloop.counter }}{{ row.title }}{% endfor %}{% endif %}"
                '{% if invoice_url %}{{ invoice_url }}{% endif %}{{ nickname|default:"there" }}'
                "{{ login_url }}{% if email == True %}{% endif %}"
                "{% endblock %}"
            )
        )

        self.assertEqual(check["unknown_variables"], [])
        self.assertEqual(check["errors"], [])

    def test_a_value_empty_for_some_recipients_is_counted(self) -> None:
        _response, check = self._check(
            subject="{{ phone }} {{ full_name }}", text="{% if phone %}{{ phone }}{% endif %}"
        )

        self.assertEqual(check["empty_variables"], [{"name": "phone", "count": 1}])

    def test_a_blank_value_a_link_passed_is_a_variable(self) -> None:
        self.client.get(
            reverse("api-send-mail-detail") + "?type=manual&to=a@example.com&rejection_reason=&rejection_reason_html="
        )

        _response, check = self._check(html="<p>{{ rejection_reason_html }}</p>")

        self.assertEqual(check["unknown_variables"], [])
        self.assertEqual(check["empty_variables"], [{"name": "rejection_reason_html", "count": 1}])

    def test_the_standard_decision_mails_raise_no_alarm(self) -> None:
        # The layout's logo is not in the test storage, which the check refuses.
        EmailTemplate.objects.filter(name="email-layout").update(html_content="{% block content %}{% endblock %}")
        # What a decision without a message hands to Send Mail.
        handoff = {
            "membership_type": "Individual",
            "membership_type_code": "individual",
            "membership_request_id": "7",
            "membership_committee_email": "committee@example.com",
        }
        for name, context in (
            (
                settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME,
                dict.fromkeys(("rejection_reason", "rejection_reason_text", "rejection_reason_html"), ""),
            ),
            (
                settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME,
                {"application_url": "https://example.com/r/7"}
                | dict.fromkeys(("rfi_message", "rfi_message_text", "rfi_message_html"), ""),
            ),
        ):
            with self.subTest(template=name):
                query = {"type": "manual", "to": "a@example.com", "template": name, **handoff, **context}

                check = self.client.get(reverse("api-send-mail-detail"), query).json()["compose"]["check"]

                self.assertEqual(check["errors"], [])
                self.assertEqual(check["unknown_variables"], [])

    def test_a_template_mistake_says_where_it_is(self) -> None:
        response, check = self._check(subject="Fine", html="<p>\n{% if email %}</p>", text="Fine")

        self.assertEqual(response.status_code, 400)
        [error] = check["errors"]
        self.assertEqual(
            {key: error[key] for key in ("part", "line", "tag", "end_tag")},
            {"part": "html", "line": 2, "tag": "if email", "end_tag": "endif"},
        )

    def test_a_mistake_only_rendering_finds_is_reported_too(self) -> None:
        response, check = self._check(html='{% extends "no-such-layout" %}')

        self.assertEqual(response.status_code, 400)
        [error] = check["errors"]
        self.assertIsNone(error["part"])
        self.assertIn("no-such-layout", error["message"])
