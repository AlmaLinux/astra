
import io
import json
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from requests.exceptions import ConnectionError as RequestsConnectionError

from core.freeipa.client import clear_current_viewer_username, set_current_viewer_username
from core.freeipa.user import FreeIPAUser
from core.models import (
    AccountInvitation,
    AccountInvitationSend,
    FreeIPAPermissionGrant,
    MailRun,
    MailRunKind,
    Organization,
)
from core.permissions import ASTRA_ADD_SEND_MAIL
from core.public_urls import PublicBaseUrlConfigurationError
from core.tests.fake_freeipa_client import fake_freeipa_client
from core.tests.utils_test_data import (
    deliver_mail_runs_inline,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)
from core.views_send_mail import _CSV_SESSION_KEY, _PREVIEW_CONTEXT_SESSION_KEY, _parse_csv_upload


class SendMailUrlHelperTests(SimpleTestCase):
    def test_send_mail_url_builds_expected_query_params(self) -> None:
        from core.views_utils import send_mail_url

        url = send_mail_url(
            to_type="manual",
            to="user@example.com",
            template_name="template.name",
            extra_context={
                "membership_request_id": "42",
                "organization_name": "Example Org",
            },
            action_status="approved",
            reply_to="committee@example.com",
        )

        parts = urlsplit(url)
        query = parse_qs(parts.query)

        self.assertEqual(parts.path, reverse("send-mail"))
        self.assertEqual(query["type"], ["manual"])
        self.assertEqual(query["to"], ["user@example.com"])
        self.assertEqual(query["template"], ["template.name"])
        self.assertEqual(query["membership_request_id"], ["42"])
        self.assertEqual(query["organization_name"], ["Example Org"])
        self.assertEqual(query["reply_to"], ["committee@example.com"])
        self.assertEqual(query["action_status"], ["approved"])


def _deliver_send_mail_inline(test_case) -> None:
    """Deliver Send Mail runs as soon as they are recorded instead of waiting for the timer."""
    patcher = deliver_mail_runs_inline()
    patcher.start()
    test_case.addCleanup(patcher.stop)


class SendMailTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        _deliver_send_mail_inline(self)
        # The page lists the directory for its user picker; tests that care patch their own users.
        self.enterContext(patch("core.freeipa.user.FreeIPAUser.all", return_value=[]))

    def _send_mail_initial_payload(self, response) -> dict[str, object]:
        """The send-mail detail API's answer: the page's starting state."""
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_parse_csv_upload_supports_cr_separated_rows_with_multiline_quoted_fields(self) -> None:
        csv_file = io.BytesIO(b'Email,Display Name\ruser@example.com,"Alice\rUser"\r')

        preview, recipients, var_names = _parse_csv_upload(csv_file)

        self.assertEqual(preview.recipient_count, 1)
        self.assertEqual(recipients, [{"email": "user@example.com", "display_name": "Alice\rUser"}])
        self.assertEqual(var_names, ["email", "display_name"])

    def test_send_mail_get_renders_vue_shell_contract(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            resp = self.client.get(reverse("send-mail"))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-send-mail-root=""')
        self.assertContains(resp, 'data-send-mail-recipients-url="/api/v1/email-tools/send-mail/recipients"')
        self.assertContains(resp, 'data-send-mail-send-url="/api/v1/email-tools/send-mail/send"')
        self.assertContains(resp, 'data-send-mail-preview-url="/api/v1/email-tools/send-mail/render-preview"')
        self.assertContains(resp, 'data-send-mail-attachments-upload-url="/api/v1/email-tools/send-mail/attachments"')
        self.assertContains(resp, "Loading send mail...")
        self.assertNotContains(resp, 'id="send-mail-form"')

    def test_send_mail_page_is_a_get_only_shell(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            resp = self.client.post(
                reverse("send-mail"),
                data={"recipient_mode": "manual", "manual_to": "jim@example.com", "action": "send", "subject": "Hi"},
            )

        self.assertEqual(resp.status_code, 405)
        queue_mock.assert_not_called()

    def test_send_mail_apis_require_permission_and_post(self) -> None:
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        data = {"recipient_mode": "manual", "manual_to": "jim@example.com", "subject": "Hi", "text_content": "Hi"}

        with (
            patch_freeipa_users(alice),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            denied = [
                self.client.post(reverse("api-send-mail-recipients"), data=data),
                self.client.post(reverse("api-send-mail-send"), data=data),
                self.client.post(reverse("api-send-mail-render-preview"), data=data),
            ]

        self.assertEqual([resp.status_code for resp in denied], [403, 403, 403])
        queue_mock.assert_not_called()

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        with patch_freeipa_users(reviewer):
            wrong_method = [
                self.client.get(reverse("api-send-mail-recipients")),
                self.client.get(reverse("api-send-mail-send")),
                self.client.get(reverse("api-send-mail-render-preview")),
                self.client.get(reverse("api-send-mail-attachments")),
            ]

        for resp in wrong_method:
            self.assertEqual(resp.status_code, 405)
            self.assertEqual(resp.json(), {"ok": False, "error": "Method not allowed."})

    def test_send_mail_get_embeds_data_only_payload(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        EmailTemplate.objects.update_or_create(
            name="account-invite",
            defaults={
                "subject": "Account invite",
                "content": "Hello {{ email }}",
                "html_content": "<p>Hello {{ email }}</p>",
            },
        )

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail"))

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["selected_recipient_mode"], "")
        self.assertEqual(payload["action_status"], "")
        self.assertTrue(payload["templates"])
        self.assertTrue(any(template["name"] == "account-invite" for template in payload["templates"]))
        self.assertTrue(all(set(template.keys()) == {"id", "name"} for template in payload["templates"]))
        self.assertEqual(
            payload["recipient_preview"],
            {
                "variables": [],
                "recipient_count": 0,
                "first_context": {},
                "left_out": [],
                "duplicates": [],
                "recipients": [],
            },
        )
        self.assertEqual(
            {field["name"] for field in payload["form"]["fields"]},
            {
                "recipient_mode",
                "group_cn",
                "user_usernames",
                "csv_file",
                "manual_to",
                "cc",
                "bcc",
                "reply_to",
                "email_template_id",
                "subject",
                "html_content",
                "text_content",
                "invitation_action",
                "invitation_org_id",
                "extra_context_json",
                "confirm_large_run",
                "confirm_no_subject",
            },
        )
        self.assertEqual(payload["confirm_recipient_threshold"], settings.SEND_MAIL_CONFIRM_RECIPIENT_THRESHOLD)
        self.assertEqual(
            payload["compose"]["preview"],
            {"subject": "", "html": "", "text": ""},
        )
        self.assertNotIn("submit_url", payload)
        self.assertNotIn("created_template_id", payload)
        self.assertNotIn("preview_url", payload)
        self.assertNotIn("back_url", payload)
        self.assertNotIn("page_title", payload)
        recipient_mode_field = next(field for field in payload["form"]["fields"] if field["name"] == "recipient_mode")
        self.assertNotIn("options", recipient_mode_field)

    def test_group_recipients_show_variables_and_count(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        class _FakeGroup:
            cn = "example-group"
            description = ""

            def member_usernames_recursive(self) -> set[str]:
                return {"alice", "bob"}

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "displayname": ["Alice User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "displayname": ["Bob User"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        with (
            patch_freeipa_users(reviewer, alice, bob),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=_FakeGroup()),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[_FakeGroup()]),
        ):
            resp = self.client.post(
                reverse("api-send-mail-recipients"),
                data={
                    "recipient_mode": "group",
                    "group_cn": "example-group",
                },
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(set(payload), {"ok", "recipient_preview"})
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 2)
        self.assertEqual(payload["recipient_preview"]["left_out"], [])
        self.assertIn(
            {"name": "full_name", "example": "Alice User"},
            payload["recipient_preview"]["variables"],
        )
        # Template previews render against the first recipient from now on.
        self.assertEqual(self.client.session[_PREVIEW_CONTEXT_SESSION_KEY]["full_name"], "Alice User")

    def test_a_group_whose_members_cannot_all_be_read_is_not_sent_to(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        data = {
            "recipient_mode": "group",
            "group_cn": "everyone",
            "subject": "Hello",
            "text_content": "Hi {{ full_name }}",
            "html_content": "<p>Hi {{ full_name }}</p>",
        }

        with fake_freeipa_client() as freeipa:
            freeipa.add_user("reviewer")
            freeipa.add_user("alice", mail=["alice@example.com"])
            freeipa.add_group(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, members=["reviewer"])
            freeipa.add_group("everyone", members=["alice"], member_groups=["regions"])
            freeipa.add_group("regions", member_groups=["europe"])
            freeipa.failures = {("group_find", "europe"): RequestsConnectionError("down")}
            responses = [
                self.client.post(reverse(route), data=data, headers={"Accept": "application/json"})
                for route in ("api-send-mail-recipients", "api-send-mail-send")
            ]

        for response in responses:
            self.assertEqual(response.status_code, 503)
            self.assertIn("Please try again later.", response.json()["error"])
        self.assertFalse(MailRun.objects.exists())

    def test_recipient_posts_validate_names_without_listing_the_directory(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})

        class _FakeGroup:
            cn = "example-group"
            description = ""

            def member_usernames_recursive(self) -> set[str]:
                return {"alice"}

        def _get_group(cn: str) -> _FakeGroup | None:
            return _FakeGroup() if cn == "example-group" else None

        with (
            patch_freeipa_users(reviewer, alice),
            patch("core.freeipa.group.FreeIPAGroup.get", side_effect=_get_group),
            patch("core.freeipa.group.FreeIPAGroup.all", side_effect=AssertionError("listed every group")),
            patch("core.views_send_mail._user_select_choices", side_effect=AssertionError("built every user choice")),
        ):
            url =reverse("api-send-mail-recipients")
            known_group = self.client.post(url, data={"recipient_mode": "group", "group_cn": "example-group"})
            unknown_group = self.client.post(url, data={"recipient_mode": "group", "group_cn": "nope"})
            known_user = self.client.post(url, data={"recipient_mode": "users", "user_usernames": ["alice"]})
            unknown_user = self.client.post(url, data={"recipient_mode": "users", "user_usernames": ["nobody"]})

        self.assertEqual(known_group.status_code, 200)
        self.assertEqual(known_user.status_code, 200)
        self.assertEqual(unknown_group.status_code, 400)
        self.assertIn("group_cn", unknown_group.json()["errors"])
        self.assertEqual(unknown_user.status_code, 400)
        self.assertIn("user_usernames", unknown_user.json()["errors"])

    def test_recipients_api_reports_why_no_recipients_were_loaded(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            no_mode = self.client.post(reverse("api-send-mail-recipients"), data={})
            no_csv = self.client.post(reverse("api-send-mail-recipients"), data={"recipient_mode": "csv"})
            no_manual = self.client.post(reverse("api-send-mail-recipients"), data={"recipient_mode": "manual"})

        self.assertEqual(no_mode.status_code, 400)
        self.assertEqual(no_mode.json(), {"ok": False, "error": "Choose Group, Users, CSV, or Manual recipients."})
        self.assertEqual(no_csv.json(), {"ok": False, "error": "Upload a CSV."})
        self.assertEqual(no_manual.json(), {"ok": False, "error": "Add one or more recipient email addresses."})
        self.assertNotIn(_PREVIEW_CONTEXT_SESSION_KEY, self.client.session)

    def _post_as_reviewer(self, route: str, data: dict[str, object]):
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        with patch_freeipa_users(reviewer), patch("core.freeipa.group.FreeIPAGroup.get", return_value=None):
            return self.client.post(reverse(route), data=data)

    def _upload_csv(self, content: bytes, **extra: str):
        csv_file = io.BytesIO(content)
        csv_file.name = "recipients.csv"
        return self._post_as_reviewer("api-send-mail-recipients", {"recipient_mode": "csv", "csv_file": csv_file, **extra})

    def test_a_recipient_choice_that_names_nobody_loads_and_sends_nothing(self) -> None:
        for data, reason in (
            ({"recipient_mode": "group"}, "Select a group."),
            ({"recipient_mode": "users"}, "Select one or more users."),
        ):
            for route in ("api-send-mail-recipients", "api-send-mail-send"):
                with self.subTest(reason=reason, route=route):
                    response = self._post_as_reviewer(route, {**data, "subject": "S", "text_content": "T"})

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json(), {"ok": False, "error": reason})
        self.assertFalse(MailRun.objects.exists())

    def test_a_link_to_a_group_that_is_gone_says_so(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=None),
        ):
            payload = self.client.get(reverse("api-send-mail-detail") + "?type=group&to=gone").json()

        self.assertEqual(payload["load_errors"], [{"code": "recipients", "value": "Group not found."}])
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 0)

    def test_unusable_csv_uploads_are_refused_with_the_reason_and_not_kept(self) -> None:
        for content, reason in (
            (b"\n", "CSV is empty."),
            (b",,\nalice@example.com,b,c\n", "CSV header row is missing."),
            (b"Name,Mail address\nAlice,alice@example.com\n", "CSV must contain an Email column."),
        ):
            with self.subTest(reason=reason):
                response = self._upload_csv(content)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"ok": False, "error": reason})
                self.assertNotIn(_CSV_SESSION_KEY, self.client.session)

    def test_csv_headers_become_distinct_variables_and_rows_without_an_email_are_counted_as_skipped(self) -> None:
        response = self._upload_csv(
            b"Email,Name,name,2nd line,###\n"
            b"alice@example.com,Alice,Al,x,y,cell without a header\n"
            b" ,Nobody,,,\n"
            # What a spreadsheet exports for an empty row; nobody was left out here.
            b",,,,\n"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.session[_CSV_SESSION_KEY]["recipients"],
            [{"email": "alice@example.com", "name": "Alice", "name_2": "Al", "field_2nd_line": "x", "field": "y"}],
        )
        # The saved upload is used again without the file, and says the same.
        for answer in (response, self._post_as_reviewer("api-send-mail-recipients", {"recipient_mode": "csv"})):
            preview = answer.json()["recipient_preview"]
            self.assertEqual(
                (preview["recipient_count"], preview["left_out"]), (1, [{"row": 3, "username": None, "address": ""}])
            )

    def test_csv_columns_with_the_same_header_are_all_kept(self) -> None:
        for headers, values, expected in (
            ("Email,Email", "a@example.com,b@example.com", {"email": "a@example.com", "email_2": "b@example.com"}),
            ("Email,Name,Name", "a@example.com,Al,Bo", {"email": "a@example.com", "name": "Al", "name_2": "Bo"}),
            (
                "Email,name_2,name,name",
                "a@example.com,x,y,z",
                {"email": "a@example.com", "name_2": "x", "name": "y", "name_3": "z"},
            ),
        ):
            with self.subTest(headers=headers):
                response = self._upload_csv(f"{headers}\n{values}\n".encode())

                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.client.session[_CSV_SESSION_KEY]["recipients"], [expected])
                self.assertLessEqual(
                    expected.items(), dict(response.json()["recipient_preview"]["first_context"]).items()
                )

    def test_a_csv_that_is_not_utf8_keeps_its_accented_names(self) -> None:
        response = self._upload_csv("Email,Name\njose@example.com,Jos\u00e9\n".encode("latin-1"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.session[_CSV_SESSION_KEY]["recipients"],
            [{"email": "jose@example.com", "name": "Jos\u00e9"}],
        )

    def test_a_csv_column_wins_over_a_link_variable_of_the_same_name(self) -> None:
        response = self._upload_csv(
            b"Email,Company\nalice@example.com,From the CSV\n",
            extra_context_json=json.dumps({"company": "From the link", "Project Name": "Atomic", "blank": " "}),
        )

        context = response.json()["recipient_preview"]["first_context"]
        self.assertEqual(context["company"], "From the CSV")
        self.assertEqual(context["project_name"], "Atomic")
        self.assertNotIn("blank", context)

    def test_link_variables_that_read_alike_are_all_kept(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with patch_freeipa_users(reviewer), patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]):
            payload = self.client.get(
                reverse("api-send-mail-detail") + "?type=manual&to=a@example.com&team-name=one&team_name=two&blank="
            ).json()

        context = payload["recipient_preview"]["first_context"]
        self.assertEqual((context["team_name"], context["team_name_2"]), ("one", "two"))
        self.assertNotIn("blank", context)

    def test_a_template_the_preview_refuses_still_opens_without_a_preview(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        template = EmailTemplate.objects.create(name="oversized", subject='{{ 1|stringformat:"2000000000d" }}', content="T")

        with patch_freeipa_users(reviewer), patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]):
            # A link may name the template by id.
            response = self.client.get(reverse("api-send-mail-detail") + f"?type=manual&to=a@example.com&template={template.pk}")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["compose"]["selected_template_id"], template.pk)
        self.assertEqual(payload["compose"]["preview"], {"subject": "", "html": "", "text": ""})
        self.assertEqual(payload["load_errors"], [])

    def test_a_second_send_is_refused_while_the_first_is_still_going_out(self) -> None:
        from post_office.models import Email

        MailRun.objects.create(kind=MailRunKind.send_mail, scope="reviewer", actor="reviewer")

        double_click = self._post_manual_send(["b@example.com"])
        # Two submits at once both pass that check; the database lets only one run start.
        with patch("core.mail_runs.read", return_value=None):
            race = self._post_manual_send(["b@example.com"])

        for response in (double_click, race):
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {"ok": False, "error": "Your previous send is still in progress."})
        self.assertEqual(MailRun.objects.count(), 1)
        self.assertFalse(Email.objects.filter(subject="Audit me").exists())

    def test_csv_recipients_show_header_variables(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        csv_bytes = b"Email,Display Name,Company\nalice@example.com,Alice User,Acme\n"
        csv_file = io.BytesIO(csv_bytes)
        csv_file.name = "recipients.csv"

        with patch_freeipa_users(reviewer):
            resp = self.client.post(
                reverse("api-send-mail-recipients"),
                data={
                    "recipient_mode": "csv",
                    "csv_file": csv_file,
                },
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        # The upload is kept so later requests can reuse it without the file.
        self.assertEqual(
            self.client.session[_CSV_SESSION_KEY]["recipients"],
            [{"email": "alice@example.com", "display_name": "Alice User", "company": "Acme"}],
        )
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 1)
        self.assertIn({"name": "email", "example": "alice@example.com"}, payload["recipient_preview"]["variables"])
        self.assertIn(
            {"name": "display_name", "example": "Alice User"},
            payload["recipient_preview"]["variables"],
        )
        self.assertIn({"name": "company", "example": "Acme"}, payload["recipient_preview"]["variables"])

    def test_get_prefills_group_recipients_from_query_params(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        class _FakeGroup:
            cn = "example-group"
            description = ""

            def member_usernames_recursive(self) -> set[str]:
                return {"alice", "bob"}

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "displayname": ["Alice User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "displayname": ["Bob User"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        with (
            patch_freeipa_users(reviewer, alice, bob),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=_FakeGroup()),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[_FakeGroup()]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=group&to=example-group")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["selected_recipient_mode"], "group")
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 2)
        self.assertIn({"name": "full_name", "example": "Alice User"}, payload["recipient_preview"]["variables"])
        self.assertIn({"name": "email", "example": "alice@example.com"}, payload["recipient_preview"]["variables"])
        group_field = next(field for field in payload["form"]["fields"] if field["name"] == "group_cn")
        self.assertEqual(group_field["value"], "example-group")

    def test_get_prefills_reply_to_from_query_params(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        reply_to_raw = "replies@example.com,support@example.com"
        url = reverse("api-send-mail-detail") + f"?reply_to={quote(reply_to_raw)}"

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        reply_to_field = next(field for field in payload["form"]["fields"] if field["name"] == "reply_to")
        self.assertEqual(reply_to_field["value"], reply_to_raw)

    def test_get_prefills_bcc_from_query_params_and_does_not_treat_bcc_as_extra_context(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        bcc_raw = "bcc1@example.com"
        url = reverse("api-send-mail-detail") + f"?bcc={quote(bcc_raw)}"

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)

        payload = self._send_mail_initial_payload(resp)
        bcc_field = next(field for field in payload["form"]["fields"] if field["name"] == "bcc")
        self.assertEqual(bcc_field["value"], bcc_raw)

        extra_context_raw = next(
            field["value"] for field in payload["form"]["fields"] if field["name"] == "extra_context_json"
        )
        self.assertNotIn("bcc", json.loads(extra_context_raw or "{}"))

    def test_empty_group_still_shows_placeholder_variable_examples(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        class _EmptyGroup:
            cn = "empty-group"
            description = ""

            def member_usernames_recursive(self) -> set[str]:
                return set()

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=_EmptyGroup()),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[_EmptyGroup()]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=group&to=empty-group")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 0)
        self.assertIn({"name": "username", "example": "-username-"}, payload["recipient_preview"]["variables"])
        self.assertIn({"name": "first_name", "example": "-first_name-"}, payload["recipient_preview"]["variables"])
        self.assertIn({"name": "last_name", "example": "-last_name-"}, payload["recipient_preview"]["variables"])
        self.assertIn({"name": "email", "example": "-email-"}, payload["recipient_preview"]["variables"])
        self.assertIn({"name": "full_name", "example": "-full_name-"}, payload["recipient_preview"]["variables"])

    def test_get_prefills_manual_recipients_from_query_params(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=manual&to=jim@example.com")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["selected_recipient_mode"], "manual")
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 1)
        self.assertIn({"name": "email", "example": "jim@example.com"}, payload["recipient_preview"]["variables"])
        manual_to_field = next(field for field in payload["form"]["fields"] if field["name"] == "manual_to")
        self.assertEqual(manual_to_field["value"], "jim@example.com")

    def test_a_message_without_a_template_starts_with_a_greeting_in_the_email_layout(self) -> None:
        from post_office.models import Email, EmailTemplate

        # The seeded layout's logo is not in the test storage.
        EmailTemplate.objects.filter(name="email-layout").update(
            html_content="<b>LAYOUT</b>{% block content %}{% endblock %}"
        )
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        alice = FreeIPAUser(
            "alice", {"uid": ["alice"], "givenname": ["Alice"], "sn": ["User"], "mail": ["alice@example.com"]}
        )

        with patch_freeipa_users(reviewer, alice), patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]):
            payload = self._send_mail_initial_payload(
                self.client.get(reverse("api-send-mail-detail") + "?type=users&to=alice")
            )
            message = {
                field["name"]: field["value"]
                for field in payload["form"]["fields"]
                if field["name"] in {"subject", "html_content", "text_content"}
            }
            # An address nobody has a name for must not be greeted with "Hello ,".
            sent = self.client.post(
                reverse("api-send-mail-send"),
                {"recipient_mode": "manual", "manual_to": "jim@example.com", **message},
            )

        preview = payload["compose"]["preview"]
        self.assertEqual(preview["subject"], "Important information")
        self.assertIn("LAYOUT", preview["html"])
        self.assertIn("<p>Hello Alice User,</p>", preview["html"])
        self.assertEqual(preview["text"].strip(), "Hello Alice User,")
        self.assertEqual(
            payload["compose"]["check"], {"errors": [], "unknown_variables": [], "empty_variables": []}
        )
        self.assertEqual(sent.status_code, 200, sent.content)
        email = Email.objects.get(to="jim@example.com")
        self.assertIn("<p>Hello there,</p>", email.html_message)
        self.assertEqual(email.message.strip(), "Hello there,")

    def test_get_with_an_invalid_manual_recipient_loads_no_recipients(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=manual&to=not-an-email")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["selected_recipient_mode"], "manual")
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 0)
        self.assertEqual(
            payload["recipient_preview"]["left_out"], [{"row": None, "username": None, "address": "not-an-email"}]
        )
        self.assertEqual(payload["load_errors"], [])

    def test_get_shows_membership_action_notice(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=manual&to=alice@example.com&action_status=approved")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["selected_recipient_mode"], "manual")
        self.assertEqual(payload["action_status"], "approved")
        manual_to_field = next(field for field in payload["form"]["fields"] if field["name"] == "manual_to")
        self.assertEqual(manual_to_field["value"], "alice@example.com")

    def test_send_api_refuses_templates_the_preview_would_refuse_without_starting_a_run(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        # Rendered once per recipient inside the shared mail runner, so it must be refused before the run.
        for field, source in (
            ("subject", '{{ 1|stringformat:"2000000000d" }}'),
            ("text_content", "{% for a in x %}{% for b in x %}{% for c in x %}{{ c }}{% endfor %}{% endfor %}{% endfor %}"),
            ("html_content", '{% for c in "abcdefghij" %}{{ c }}{% endfor %}'),
        ):
            data = {"recipient_mode": "manual", "manual_to": "alice@example.com", "subject": "S", "text_content": "T"}
            data[field] = source
            with (
                self.subTest(field=field),
                patch_freeipa_users(reviewer),
                patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
                patch("core.mail_runner.queue_composed_email") as queue_mock,
            ):
                resp = self.client.post(reverse("api-send-mail-send"), data=data)

                self.assertEqual(resp.status_code, 400)
                queue_mock.assert_not_called()
        self.assertFalse(MailRun.objects.exists())

    def test_send_api_refuses_when_there_are_no_recipients(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        session = self.client.session
        session[_CSV_SESSION_KEY] = {"var_names": ["email"], "recipients": [], "left_out": [], "duplicates": []}
        session.save()

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={"recipient_mode": "csv", "subject": "Hello", "text_content": "Hi"},
            )

        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json(), {"ok": False, "error": "No recipients to send to."})
        queue_mock.assert_not_called()

    def test_get_extra_query_params_are_added_to_context(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get(
                reverse("api-send-mail-detail") + "?type=manual&to=jim@example.com&foo=bar&project-name=Atomic+SIG"
            )

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertIn({"name": "foo", "example": "bar"}, payload["recipient_preview"]["variables"])
        self.assertIn({"name": "project_name", "example": "Atomic SIG"}, payload["recipient_preview"]["variables"])
        self.assertEqual(payload["recipient_preview"]["first_context"]["foo"], "bar")
        self.assertEqual(payload["recipient_preview"]["first_context"]["project_name"], "Atomic SIG")

    def test_get_prefills_users_recipients_from_query_params(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )
        # Make Bob intentionally less complete so Alice wins the "best example" selection.
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "sn": ["User"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        with (
            patch_freeipa_users(reviewer, alice, bob),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[alice, bob]),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=users&to=alice,bob")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["selected_recipient_mode"], "users")
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 2)
        self.assertIn({"name": "email", "example": "alice@example.com"}, payload["recipient_preview"]["variables"])
        user_field = next(field for field in payload["form"]["fields"] if field["name"] == "user_usernames")
        self.assertEqual(user_field["value"], ["alice", "bob"])

    def test_get_prefills_users_includes_private_profile_recipient_email(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

        set_current_viewer_username("reviewer")
        try:
            private_user_redacted = FreeIPAUser(
                "bob",
                {
                    "uid": ["bob"],
                    "givenname": ["Bob"],
                    "sn": ["User"],
                    "mail": ["bob@example.com"],
                    "fasIsPrivate": ["TRUE"],
                    "memberof_group": [],
                },
            )
        finally:
            clear_current_viewer_username()

        private_user_unredacted = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "mail": ["bob@example.com"],
                "fasIsPrivate": ["TRUE"],
                "memberof_group": [],
            },
            respect_privacy=False,
        )

        def _get_user(username: str, **_kwargs):
            if username == "reviewer":
                return reviewer
            if username == "bob":
                if _kwargs.get("respect_privacy", True):
                    return private_user_redacted
                return private_user_unredacted
            return None

        with (
            patch("core.freeipa.user.FreeIPAUser.get", side_effect=_get_user),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[private_user_redacted]),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=users&to=bob")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["selected_recipient_mode"], "users")
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 1)
        self.assertIn({"name": "email", "example": "bob@example.com"}, payload["recipient_preview"]["variables"])

    def test_get_prefills_users_logs_warning_when_selected_user_has_no_email(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )
        missing_email_user = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "sn": ["User"],
                "memberof_group": [],
            },
        )

        with (
            patch_freeipa_users(reviewer, missing_email_user),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[missing_email_user]),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            self.assertLogs("core.views_send_mail", level="WARNING") as captured,
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=users&to=bob")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["selected_recipient_mode"], "users")
        self.assertEqual(payload["recipient_preview"]["recipient_count"], 0)
        self.assertEqual(
            payload["recipient_preview"]["left_out"], [{"row": None, "username": "bob", "address": ""}]
        )
        self.assertTrue(any("skipped recipients" in line.lower() for line in captured.output))

    def test_variable_examples_choose_best_context_and_placeholder_missing(self) -> None:
        login_as_freeipa(self.client, "reviewer")

        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        class _FakeGroup:
            cn = "example-group"
            description = ""

            def member_usernames_recursive(self) -> set[str]:
                return {"alice", "bob"}

        # Alice is first in sorted order but has fewer filled vars.
        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )
        # Bob is more complete but intentionally missing last_name to trigger placeholder.
        bob = FreeIPAUser(
            "bob",
            {
                "uid": ["bob"],
                "givenname": ["Bob"],
                "mail": ["bob@example.com"],
                "memberof_group": [],
            },
        )

        with (
            patch_freeipa_users(reviewer, alice, bob),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=_FakeGroup()),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[_FakeGroup()]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=group&to=example-group")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertIn({"name": "first_name", "example": "Bob"}, payload["recipient_preview"]["variables"])
        self.assertIn({"name": "last_name", "example": "-last_name-"}, payload["recipient_preview"]["variables"])

    def test_get_prefills_email_template_from_query_param(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        tpl = EmailTemplate.objects.create(
            name="send-mail-prefill",
            subject="Hello {{ email }}",
            content="Text body for {{ email }}",
            html_content="<p>HTML body for {{ email }}</p>",
        )

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=manual&to=jim@example.com&template=send-mail-prefill")

        self.assertEqual(resp.status_code, 200)
        payload = self._send_mail_initial_payload(resp)
        self.assertEqual(payload["compose"]["selected_template_id"], tpl.pk)
        subject_field = next(field for field in payload["form"]["fields"] if field["name"] == "subject")
        text_field = next(field for field in payload["form"]["fields"] if field["name"] == "text_content")
        html_field = next(field for field in payload["form"]["fields"] if field["name"] == "html_content")
        template_field = next(field for field in payload["form"]["fields"] if field["name"] == "email_template_id")
        self.assertEqual(template_field["value"], str(tpl.pk))
        self.assertEqual(subject_field["value"], "Hello {{ email }}")
        self.assertEqual(text_field["value"], "Text body for {{ email }}")
        self.assertEqual(html_field["value"], "<p>HTML body for {{ email }}</p>")
        self.assertEqual(payload["compose"]["preview"]["subject"], "Hello jim@example.com")
        self.assertEqual(payload["compose"]["preview"]["text"], "Text body for jim@example.com")
        self.assertEqual(payload["compose"]["preview"]["html"], "<p>HTML body for jim@example.com</p>")

    def test_invalid_address_lists_are_rejected_with_field_errors(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        data = {
            "recipient_mode": "manual",
            "manual_to": "jim@example.com",
            "subject": "Hello {{ email }}",
            "text_content": "Text body for {{ email }}",
        }

        for field, value, reason in (
            ("cc", "a@example.com, nope", "Invalid CC address list: "),
            ("bcc", "nope", "Invalid BCC address list: "),
            ("reply_to", "not-an-email", "Invalid Reply-To address list: "),
            ("extra_context_json", "{", "Invalid extra context: "),
            ("extra_context_json", '["a"]', "Invalid extra context: expected JSON object"),
        ):
            with (
                self.subTest(field=field, value=value),
                patch_freeipa_users(reviewer),
                patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
                patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            ):
                for route in ("api-send-mail-recipients", "api-send-mail-send"):
                    resp = self.client.post(reverse(route), data={**data, field: value})

                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(list(resp.json()["errors"]), [field])
                    self.assertIn(reason, resp.json()["errors"][field][0])
        self.assertFalse(MailRun.objects.exists())

    def test_csv_mode_hides_org_claim_template_choice(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        EmailTemplate.objects.update_or_create(
            name="account-invite",
            defaults={
                "subject": "Account invite",
                "content": "Hello {{ email }}",
                "html_content": "<p>Hello {{ email }}</p>",
            },
        )
        EmailTemplate.objects.update_or_create(
            name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
            defaults={
                "subject": "Org claim",
                "content": "Claim {{ organization_name }}",
                "html_content": "<p>Claim {{ organization_name }}</p>",
            },
        )

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            resp = self.client.get(reverse("api-send-mail-detail") + "?type=csv")

        template_names = [template["name"] for template in self._send_mail_initial_payload(resp)["templates"]]
        self.assertIn("account-invite", template_names)
        self.assertNotIn(settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME, template_names)

    def test_csv_mode_send_rejects_org_claim_template_even_if_posted(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        template = EmailTemplate.objects.create(
            name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
            subject="Org claim",
            content="Claim {{ organization_name }}",
            html_content="<p>Claim {{ organization_name }}</p>",
        )

        session = self.client.session
        session[_CSV_SESSION_KEY] = {
            "var_names": ["email"],
            "left_out": [],
            "duplicates": [],
            "recipients": [{"email": "alice@example.com"}],
        }
        session.save()

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "csv",
                    "email_template_id": str(template.pk),
                    "subject": "Hello",
                    "html_content": "<p>Hello</p>",
                    "text_content": "Hello",
                },
            )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("cannot be used with CSV recipients", resp.json()["error"])
        queue_mock.assert_not_called()

    def test_send_clears_csv_and_preview_session_data_after_success(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        session = self.client.session
        session[_CSV_SESSION_KEY] = {
            "var_names": ["email"],
            "left_out": [],
            "duplicates": [],
            "recipients": [
                {
                    "email": "alice@example.com",
                    "credential_public_id": "CRED-123",
                }
            ],
        }
        session[_PREVIEW_CONTEXT_SESSION_KEY] = {
            "email": "alice@example.com",
            "credential_public_id": "CRED-123",
        }
        session.save()

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            queue_mock.return_value = type("_QueuedEmail", (), {"id": 1})()
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "csv",
                    "subject": "Credential notice {{ credential_public_id }}",
                    "text_content": "Credential {{ credential_public_id }}",
                    "html_content": "<p>Credential {{ credential_public_id }}</p>",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "sent": 1})

        updated_session = self.client.session
        self.assertNotIn(_CSV_SESSION_KEY, updated_session)
        self.assertNotIn(_PREVIEW_CONTEXT_SESSION_KEY, updated_session)

    def test_send_mail_never_tags_email_with_election_id(self) -> None:
        # election_id is the marker election code uses to find (and scrub) credential mail;
        # a Send Mail run must not be able to forge it.
        from post_office.models import Email

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        session = self.client.session
        session[_CSV_SESSION_KEY] = {
            "var_names": ["email", "election_id"],
            "left_out": [],
            "duplicates": [],
            "recipients": [
                {
                    "email": "alice@example.com",
                    "election_id": "5",
                }
            ],
        }
        session.save()

        def _queue_email(**kwargs):
            return Email(
                from_email=kwargs["sender"],
                to=kwargs["recipients"][0],
                cc="",
                bcc="",
                subject=str(kwargs["subject_source"]),
                message=str(kwargs["text_source"]),
                html_message=str(kwargs["html_source"]),
            )

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email", side_effect=_queue_email),
        ):
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "csv",
                    "subject": "Credential notice",
                    "text_content": "Credential text",
                    "html_content": "<p>Credential html</p>",
                },
            )

        self.assertEqual(response.status_code, 200)
        queued = Email.objects.order_by("-id").first()
        assert queued is not None

        ctx = queued.context or {}
        if isinstance(ctx, str):
            ctx = json.loads(ctx)

        self.assertNotIn("election_id", ctx)

    def _post_manual_send(self, emails: list[str], **extra: str):
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        with patch_freeipa_users(reviewer):
            return self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": ", ".join(emails),
                    "reply_to": "replies@example.com",
                    "subject": "Audit me",
                    "text_content": "Hi",
                    "html_content": "<p>Hi</p>",
                    **extra,
                },
            )

    def test_send_logs_the_run_and_stamps_the_sender_on_each_email(self) -> None:
        from post_office.models import Email

        with self.assertLogs("core.views_send_mail", level="INFO") as logs:
            response = self._post_manual_send(["a@example.com", "b@example.com"])

        self.assertEqual(response.status_code, 200)
        [record] = [record for record in logs.records if getattr(record, "event", "") == "astra.send_mail.run"]
        self.assertEqual(
            (record.actor, record.recipient_mode, record.recipient_count, record.subject, record.reply_to),
            ("reviewer", "manual", 2, "Audit me", ["replies@example.com"]),
        )
        contexts = [email.context for email in Email.objects.filter(subject="Audit me")]
        self.assertEqual(contexts, [{"send_mail_actor": "reviewer"}] * 2)

    def test_a_mail_without_a_subject_needs_confirmation(self) -> None:
        from post_office.models import Email

        for subject in ("", "  "):
            with self.subTest(subject=subject):
                refused = self._post_manual_send(["a@example.com"], subject=subject)

                self.assertEqual(refused.status_code, 400)
                self.assertIn("without a subject", refused.json()["error"])
                self.assertFalse(Email.objects.exists())

        confirmed = self._post_manual_send(["a@example.com"], subject="", confirm_no_subject="true")

        self.assertEqual(confirmed.json(), {"ok": True, "sent": 1})
        self.assertEqual(Email.objects.get().subject, "")

    @override_settings(SEND_MAIL_CONFIRM_RECIPIENT_THRESHOLD=2)
    def test_runs_above_the_threshold_need_confirmation(self) -> None:
        from post_office.models import Email

        three = ["a@example.com", "b@example.com", "c@example.com"]

        refused = self._post_manual_send(three)
        at_threshold = self._post_manual_send(three[:2])
        confirmed = self._post_manual_send(three, confirm_large_run="1")

        self.assertEqual(refused.status_code, 400)
        self.assertIn("confirm", refused.json()["error"].lower())
        self.assertEqual(at_threshold.json(), {"ok": True, "sent": 2})
        self.assertEqual(confirmed.json(), {"ok": True, "sent": 3})
        self.assertEqual(Email.objects.filter(subject="Audit me").count(), 5)

    @override_settings(SEND_MAIL_RUN_LIMIT=1)
    def test_runs_are_rate_limited_per_sender(self) -> None:
        from post_office.models import Email

        first = self._post_manual_send(["a@example.com"])
        second = self._post_manual_send(["b@example.com"])

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)
        self.assertEqual(list(Email.objects.filter(subject="Audit me").values_list("to", flat=True)), [["a@example.com"]])

    @override_settings(SEND_MAIL_CSV_MAX_BYTES=20)
    def test_oversized_csv_upload_is_a_form_error_and_is_not_kept(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        csv_file = io.BytesIO(b"Email\n" + b"alice@example.com\n" * 3)
        csv_file.name = "recipients.csv"

        with patch_freeipa_users(reviewer):
            response = self.client.post(reverse("api-send-mail-recipients"), data={"recipient_mode": "csv", "csv_file": csv_file})

        self.assertEqual(response.status_code, 400)
        self.assertIn("csv_file", response.json()["errors"])
        self.assertNotIn(_CSV_SESSION_KEY, self.client.session)

    @override_settings(SEND_MAIL_CSV_MAX_ROWS=2)
    def test_csv_with_too_many_rows_is_refused_and_is_not_kept(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        csv_file = io.BytesIO(b"Email\na@example.com\nb@example.com\nc@example.com\n")
        csv_file.name = "recipients.csv"

        with patch_freeipa_users(reviewer):
            response = self.client.post(reverse("api-send-mail-recipients"), data={"recipient_mode": "csv", "csv_file": csv_file})

        self.assertEqual(response.status_code, 400)
        self.assertIn("too many rows", response.json()["error"])
        self.assertNotIn(_CSV_SESSION_KEY, self.client.session)

    def test_send_emails_renders_per_recipient(self) -> None:
        from django.conf import settings
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        class _FakeGroup:
            cn = "example-group"
            description = ""

            def member_usernames_recursive(self) -> set[str]:
                return {"alice"}

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "displayname": ["Alice User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        EmailTemplate.objects.create(
            name="send-mail-test",
            subject="Hello {{ first_name }}",
            content="Hi {{ full_name }}",
            html_content="<p>Hi {{ full_name }}</p>",
        )

        with (
            patch_freeipa_users(reviewer, alice),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=_FakeGroup()),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[_FakeGroup()]),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            queue_mock.return_value = type("_QueuedEmail", (), {"id": 1})()
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "group",
                    "group_cn": "example-group",
                    "subject": "Hello {{ first_name }}",
                    "text_content": "Hi {{ full_name }}",
                    "html_content": "<p>Hi {{ full_name }}</p>",
                    "cc": "cc1@example.com, cc2@example.com",
                    "bcc": "bcc1@example.com",
                },
            )

        self.assertEqual(resp.status_code, 200)
        queue_mock.assert_called_once()
        kwargs = queue_mock.call_args.kwargs
        self.assertEqual(kwargs["recipients"], ["alice@example.com"])
        self.assertEqual(kwargs["sender"], settings.DEFAULT_FROM_EMAIL)
        self.assertEqual(kwargs["subject_source"], "Hello {{ first_name }}")
        self.assertEqual(kwargs["text_source"], "Hi {{ full_name }}")
        self.assertEqual(kwargs["html_source"], "<p>Hi {{ full_name }}</p>")
        self.assertEqual(kwargs["context"]["first_name"], "Alice")
        self.assertEqual(kwargs["context"]["full_name"], "Alice User")
        self.assertEqual(kwargs["cc"], ["cc1@example.com", "cc2@example.com"])
        self.assertEqual(kwargs["bcc"], ["bcc1@example.com"])

    def test_send_emails_accepts_whitespace_separated_cc_bcc(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        class _FakeGroup:
            cn = "example-group"
            description = ""

            def member_usernames_recursive(self) -> set[str]:
                return {"alice"}

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "displayname": ["Alice User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        EmailTemplate.objects.create(
            name="send-mail-test",
            subject="Hello {{ first_name }}",
            content="Hi {{ full_name }}",
            html_content="<p>Hi {{ full_name }}</p>",
        )

        with (
            patch_freeipa_users(reviewer, alice),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=_FakeGroup()),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[_FakeGroup()]),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            queue_mock.return_value = type("_QueuedEmail", (), {"id": 1})()
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "group",
                    "group_cn": "example-group",
                    "subject": "Hello {{ first_name }}",
                    "text_content": "Hi {{ full_name }}",
                    "html_content": "<p>Hi {{ full_name }}</p>",
                    "cc": "cc1@example.com\ncc2@example.com; cc3@example.com",
                    "bcc": "bcc1@example.com\n bcc2@example.com",
                },
            )

        self.assertEqual(resp.status_code, 200)
        queue_mock.assert_called_once()
        kwargs = queue_mock.call_args.kwargs
        self.assertEqual(kwargs["cc"], ["cc1@example.com", "cc2@example.com", "cc3@example.com"])
        self.assertEqual(kwargs["bcc"], ["bcc1@example.com", "bcc2@example.com"])

    def test_send_emails_sets_reply_to_header(self) -> None:
        from post_office.models import EmailTemplate

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        class _FakeGroup:
            cn = "example-group"
            description = ""

            def member_usernames_recursive(self) -> set[str]:
                return {"alice"}

        alice = FreeIPAUser(
            "alice",
            {
                "uid": ["alice"],
                "givenname": ["Alice"],
                "sn": ["User"],
                "displayname": ["Alice User"],
                "mail": ["alice@example.com"],
                "memberof_group": [],
            },
        )

        EmailTemplate.objects.create(
            name="send-mail-test",
            subject="Hello {{ first_name }}",
            content="Hi {{ full_name }}",
            html_content="<p>Hi {{ full_name }}</p>",
        )

        with (
            patch_freeipa_users(reviewer, alice),
            patch("core.freeipa.group.FreeIPAGroup.get", return_value=_FakeGroup()),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[_FakeGroup()]),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            queue_mock.return_value = type("_QueuedEmail", (), {"id": 1})()
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "group",
                    "group_cn": "example-group",
                    "subject": "Hello {{ first_name }}",
                    "text_content": "Hi {{ full_name }}",
                    "html_content": "<p>Hi {{ full_name }}</p>",
                    "reply_to": "replies@example.com, support@example.com",
                },
            )

        self.assertEqual(resp.status_code, 200)
        queue_mock.assert_called_once()
        kwargs = queue_mock.call_args.kwargs
        self.assertEqual(kwargs["reply_to"], ["replies@example.com", "support@example.com"])

    def test_send_emails_renders_extra_context_vars(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            queue_mock.return_value = type("_QueuedEmail", (), {"id": 1})()
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "jim@example.com",
                    "subject": "Hello {{ project }}",
                    "text_content": "Hi",
                    "html_content": "<p>Hi</p>",
                    "extra_context_json": json.dumps({"project": "Atomic"}),
                },
            )

        self.assertEqual(resp.status_code, 200)
        queue_mock.assert_called_once()
        kwargs = queue_mock.call_args.kwargs
        self.assertEqual(kwargs["context"]["project"], "Atomic")

    @override_settings(PUBLIC_BASE_URL="https://astra.almalinux.org")
    def test_send_emails_renders_system_context_vars(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_mock,
        ):
            queue_mock.return_value = type("_QueuedEmail", (), {"id": 1})()
            resp = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "jim@example.com",
                    "subject": "Join {{ register_url }}",
                    "text_content": "Hi",
                    "html_content": "<p>Hi</p>",
                },
            )

        self.assertEqual(resp.status_code, 200)
        queue_mock.assert_called_once()
        kwargs = queue_mock.call_args.kwargs
        self.assertEqual(kwargs["context"]["register_url"], "https://astra.almalinux.org/register/")

    def test_send_mail_org_claim_action_creates_account_invitation_on_send(self) -> None:
        from types import SimpleNamespace

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        organization = Organization.objects.create(name="Org Claim", business_contact_email="contact@example.com")

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_composed_mock,
            patch("core.account_invitations.queue_templated_email", return_value=SimpleNamespace(id=777)),
        ):
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "contact@example.com",
                    "subject": "Claim invitation",
                    "text_content": "Claim {{ organization_name }}",
                    "html_content": "<p>Claim {{ organization_name }}</p>",
                    "invitation_action": "org_claim",
                    "invitation_org_id": str(organization.pk),
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "sent": 1})
        queue_composed_mock.assert_not_called()

        invitation = AccountInvitation.objects.get(email="contact@example.com")
        self.assertEqual(invitation.organization_id, organization.pk)
        self.assertEqual(invitation.email_template_name, settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME)
        self.assertEqual(invitation.invited_by_username, "reviewer")

        send_record = AccountInvitationSend.objects.get(invitation=invitation)
        self.assertEqual(send_record.result, AccountInvitationSend.Result.queued)
        self.assertEqual(send_record.template_name, settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME)
        self.assertEqual(send_record.sent_by_username, "reviewer")
        self.assertEqual(send_record.post_office_email_id, 777)

    def test_send_mail_org_claim_action_forwards_cc_bcc_reply_to_to_templated_email(self) -> None:
        from types import SimpleNamespace

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser(
            "reviewer",
            {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]},
        )
        organization = Organization.objects.create(name="Org Claim", business_contact_email="contact@example.com")

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_composed_mock,
            patch("core.account_invitations.queue_templated_email", return_value=SimpleNamespace(id=777)) as queue_mock,
        ):
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "contact@example.com",
                    "cc": "cc1@example.com, cc2@example.com",
                    "bcc": "bcc1@example.com",
                    "reply_to": "reply@example.com",
                    "subject": "Claim invitation",
                    "text_content": "Claim {{ organization_name }}",
                    "html_content": "<p>Claim {{ organization_name }}</p>",
                    "invitation_action": "org_claim",
                    "invitation_org_id": str(organization.pk),
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "sent": 1})
        queue_composed_mock.assert_not_called()

        forwarded = queue_mock.call_args.kwargs
        self.assertEqual(forwarded.get("cc"), ["cc1@example.com", "cc2@example.com"])
        self.assertEqual(forwarded.get("bcc"), ["bcc1@example.com"])
        self.assertEqual(forwarded.get("reply_to"), ["reply@example.com"])

    def _post_org_claim(
        self,
        organization: Organization,
        username: str,
        groups: list[str],
        *,
        queue_error: Exception | None = None,
        **data: str,
    ):
        from types import SimpleNamespace

        login_as_freeipa(self.client, username)
        user = FreeIPAUser(username, {"uid": [username], "memberof_group": groups})
        with (
            patch_freeipa_users(user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch(
                "core.account_invitations.queue_templated_email",
                return_value=SimpleNamespace(id=1),
                side_effect=queue_error,
            ) as queue_mock,
        ):
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "me@example.com",
                    "subject": "Claim invitation",
                    "text_content": "Claim",
                    "html_content": "<p>Claim</p>",
                    "invitation_action": "org_claim",
                    "invitation_org_id": str(organization.pk),
                    **data,
                },
            )
        return response, queue_mock

    def test_a_claim_invitation_that_cannot_be_sent_says_why(self) -> None:
        organization = Organization.objects.create(name="Unclaimed Org", business_contact_email="c@example.com")
        committee = [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]

        for data, reason in (
            ({"manual_to": "a@example.com, b@example.com"}, "require exactly one recipient email"),
            ({"invitation_org_id": "abc"}, "missing organization context"),
            ({"invitation_org_id": str(organization.pk + 1000)}, "Selected organization was not found."),
        ):
            with self.subTest(reason=reason):
                response, queue_mock = self._post_org_claim(organization, "reviewer", committee, **data)

                self.assertEqual(response.status_code, 400)
                self.assertIn(reason, response.json()["error"])
                queue_mock.assert_not_called()
                self.assertFalse(AccountInvitation.objects.exists())

        for error, reason in (
            (PublicBaseUrlConfigurationError("unset"), "PUBLIC_BASE_URL must be configured"),
            (RuntimeError("database gone"), "Failed to queue the organization claim invitation email."),
        ):
            with self.subTest(reason=reason):
                response, _queue_mock = self._post_org_claim(organization, "reviewer", committee, queue_error=error)

                self.assertEqual(response.status_code, 400)
                self.assertIn(reason, response.json()["error"])
                self.assertEqual(AccountInvitationSend.objects.last().result, AccountInvitationSend.Result.failed)

    def test_send_mail_org_claim_action_requires_membership_access(self) -> None:
        grant_permission(
            "comms",
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        organization = Organization.objects.create(name="Unclaimed Org", business_contact_email="c@example.com")

        response, queue_mock = self._post_org_claim(organization, "writer", ["comms"])

        self.assertEqual(response.status_code, 403)
        queue_mock.assert_not_called()
        self.assertFalse(AccountInvitation.objects.exists())

    def test_send_mail_org_claim_action_rejects_claimed_organization(self) -> None:
        organization = Organization.objects.create(
            name="Claimed Org",
            business_contact_email="c@example.com",
            representative="someone",
        )
        self.assertNotEqual(organization.status, Organization.Status.unclaimed)

        response, queue_mock = self._post_org_claim(
            organization, "reviewer", [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]
        )

        self.assertEqual(response.status_code, 400)
        queue_mock.assert_not_called()
        self.assertFalse(AccountInvitation.objects.exists())

    def test_send_mail_org_claim_action_applies_rate_limit(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        organization = Organization.objects.create(name="Rate Limited Org", business_contact_email="contact@example.com")

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.views_send_mail.charge_counter", return_value=False),
            patch("core.mail_runner.queue_composed_email") as queue_composed_mock,
            patch("core.account_invitations.queue_templated_email") as queue_templated_mock,
        ):
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "contact@example.com",
                    "subject": "Claim invitation",
                    "text_content": "Claim {{ organization_name }}",
                    "html_content": "<p>Claim {{ organization_name }}</p>",
                    "invitation_action": "org_claim",
                    "invitation_org_id": str(organization.pk),
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Too many invitation send attempts", response.json()["error"])
        queue_composed_mock.assert_not_called()
        queue_templated_mock.assert_not_called()
        self.assertFalse(AccountInvitation.objects.filter(email="contact@example.com").exists())

    def test_send_mail_org_claim_action_rejects_conflict_with_other_organization(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        target_organization = Organization.objects.create(name="Target Org", business_contact_email="contact@example.com")
        other_organization = Organization.objects.create(name="Other Org", business_contact_email="other@example.com")
        invitation = AccountInvitation.objects.create(
            email="contact@example.com",
            invited_by_username="committee",
            organization=other_organization,
            email_template_name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
        )

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_composed_mock,
            patch("core.account_invitations.queue_templated_email") as queue_templated_mock,
        ):
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "contact@example.com",
                    "subject": "Claim invitation",
                    "text_content": "Claim {{ organization_name }}",
                    "html_content": "<p>Claim {{ organization_name }}</p>",
                    "invitation_action": "org_claim",
                    "invitation_org_id": str(target_organization.pk),
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("linked to a different organization", response.json()["error"])
        queue_composed_mock.assert_not_called()
        queue_templated_mock.assert_not_called()

        invitation.refresh_from_db()
        self.assertEqual(invitation.organization_id, other_organization.pk)
        self.assertFalse(invitation.sends.filter(result=AccountInvitationSend.Result.queued).exists())

    def test_send_mail_org_claim_action_rejects_invalid_manual_email(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        organization = Organization.objects.create(name="Invalid Email Org", business_contact_email="contact@example.com")

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_composed_mock,
            patch("core.account_invitations.queue_templated_email") as queue_templated_mock,
        ):
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "manual",
                    "manual_to": "invalid-email",
                    "subject": "Claim invitation",
                    "text_content": "Claim {{ organization_name }}",
                    "html_content": "<p>Claim {{ organization_name }}</p>",
                    "invitation_action": "org_claim",
                    "invitation_org_id": str(organization.pk),
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "No recipients to send to.")
        queue_composed_mock.assert_not_called()
        queue_templated_mock.assert_not_called()
        self.assertFalse(AccountInvitation.objects.filter(email="invalid-email").exists())

    def test_send_mail_org_claim_action_requires_manual_recipient_mode(self) -> None:
        import io

        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})
        organization = Organization.objects.create(name="Non-Manual Mode Org", business_contact_email="contact@example.com")

        csv_bytes = b"Email,Display Name\ncontact@example.com,Contact User\n"
        csv_file = io.BytesIO(csv_bytes)
        csv_file.name = "recipients.csv"

        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
            patch("core.mail_runner.queue_composed_email") as queue_composed_mock,
            patch("core.account_invitations.queue_templated_email") as queue_templated_mock,
        ):
            response = self.client.post(
                reverse("api-send-mail-send"),
                data={
                    "recipient_mode": "csv",
                    "csv_file": csv_file,
                    "subject": "Claim invitation",
                    "text_content": "Claim {{ organization_name }}",
                    "html_content": "<p>Claim {{ organization_name }}</p>",
                    "invitation_action": "org_claim",
                    "invitation_org_id": str(organization.pk),
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Organization claim invitations require manual recipients."})
        queue_composed_mock.assert_not_called()
        queue_templated_mock.assert_not_called()
        self.assertFalse(AccountInvitation.objects.filter(email="contact@example.com").exists())

    def test_get_prefills_org_claim_invitation_hidden_fields_from_query_params(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        url = (
            reverse("api-send-mail-detail")
            + "?type=manual&to=contact@example.com&invitation_action=org_claim&invitation_org_id=123"
        )
        with (
            patch_freeipa_users(reviewer),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=[]),
        ):
            response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        payload = self._send_mail_initial_payload(response)
        invitation_action_field = next(field for field in payload["form"]["fields"] if field["name"] == "invitation_action")
        invitation_org_id_field = next(field for field in payload["form"]["fields"] if field["name"] == "invitation_org_id")
        self.assertEqual(invitation_action_field["value"], "org_claim")
        self.assertEqual(invitation_org_id_field["value"], "123")


class UnifiedEmailPreviewSendMailTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_SEND_MAIL,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        _deliver_send_mail_inline(self)

    def test_unified_preview_requires_loaded_recipients(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        with patch_freeipa_users(reviewer):
            resp = self.client.post(
                reverse("api-send-mail-render-preview"),
                data={
                    "subject": "Hello {{ full_name }}",
                    "html_content": "<p>{{ full_name }}</p>",
                    "text_content": "{{ full_name }}",
                },
            )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("Load recipients", resp.json().get("error", ""))

    def test_unified_preview_renders_unquoted_inline_image_tag_as_url_in_html(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        reviewer = FreeIPAUser("reviewer", {"uid": ["reviewer"], "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]})

        session = self.client.session
        session[_PREVIEW_CONTEXT_SESSION_KEY] = {"full_name": "Preview User"}
        session.save()

        image_url = "http://localhost:9000/astra-media/mail-images/logo.png"
        html = f'<p>Hello</p><img src="{{% inline_image {image_url} %}}" />'

        with patch_freeipa_users(reviewer):
            resp = self.client.post(
                reverse("api-send-mail-render-preview"),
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
