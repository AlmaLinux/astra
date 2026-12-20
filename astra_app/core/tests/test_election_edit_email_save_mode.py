
import datetime

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core.freeipa.group import FreeIPAGroup
from core.models import Candidate, Election, Membership, MembershipType
from core.permissions import ASTRA_ADD_ELECTION, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.tests.test_election_email_tracking_check import TRACKING_HTML
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_election_groups,
    patch_freeipa_users,
)

_COMMITTEE = FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []})


class ElectionEditEmailSaveModeTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self.enterContext(patch_freeipa_users(make_freeipa_user("admin")))
        self.enterContext(patch_election_groups(_COMMITTEE))

    def _make_eligible(self, *, election: Election, username: str) -> None:
        mt = MembershipType.objects.create(
            code=f"voter-{username}",
            name="Voter",
            description="",
            category_id="individual",
            sort_order=1,
            enabled=True,
            votes=1,
        )
        Membership.objects.create(
            target_username=username,
            membership_type=mt,
            created_at=election.start_datetime - datetime.timedelta(days=200),
            expires_at=FAR_FUTURE,
        )

    def test_keep_existing_invalid_save_preserves_saved_email_for_followup_save(self) -> None:
        now = timezone.now()
        saved_template = EmailTemplate.objects.create(
            name="saved-template",
            subject="Saved template subject",
            html_content="<p>Saved template html</p>",
            content="Saved template text",
        )
        changed_template = EmailTemplate.objects.create(
            name="changed-template",
            subject="Changed template subject",
            html_content="<p>Changed template html</p>",
            content="Changed template text",
        )

        election = Election.objects.create(
            name="Draft",
            description="",
            url="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.draft,
            voting_email_template=saved_template,
            voting_email_subject="Saved subject",
            voting_email_html="Saved html",
            voting_email_text="Saved text",
        )

        candidate = Candidate.objects.create(
            election=election,
            freeipa_username="alice",
            nominated_by="bob",
        )
        self._make_eligible(election=election, username="alice")
        self._make_eligible(election=election, username="bob")

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        invalid_response = self.client.post(
            reverse("api-election-save-draft", args=[election.id]),
            data={
                "email_save_mode": "keep_existing",
                "name": "",
                "description": election.description,
                "url": election.url,
                "start_datetime": (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
                "end_datetime": (now + datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
                "number_of_seats": str(election.number_of_seats),
                "quorum": str(election.quorum),
                "email_template_id": str(changed_template.pk),
                "subject": "Unsaved changed subject",
                "html_content": "Unsaved changed html",
                "text_content": "Unsaved changed text",
                "candidates-TOTAL_FORMS": "1",
                "candidates-INITIAL_FORMS": "1",
                "candidates-MIN_NUM_FORMS": "0",
                "candidates-MAX_NUM_FORMS": "1000",
                "candidates-0-id": str(candidate.id),
                "candidates-0-freeipa_username": "alice",
                "candidates-0-nominated_by": "bob",
                "candidates-0-description": "",
                "candidates-0-url": "",
                "candidates-0-DELETE": "",
                "groups-TOTAL_FORMS": "0",
                "groups-INITIAL_FORMS": "0",
                "groups-MIN_NUM_FORMS": "0",
                "groups-MAX_NUM_FORMS": "1000",
            },
            follow=False,
        )

        self.assertEqual(invalid_response.status_code, 400)
        self.assertIn("name", invalid_response.json()["errors"])

        election.refresh_from_db()
        self.assertEqual(election.voting_email_template_id, saved_template.pk)
        self.assertEqual(election.voting_email_subject, "Saved subject")
        self.assertEqual(election.voting_email_html, "Saved html")
        self.assertEqual(election.voting_email_text, "Saved text")

        save_response = self.client.post(
            reverse("api-election-save-draft", args=[election.id]),
            data={
                "email_save_mode": "keep_existing",
                "name": "Draft renamed",
                "description": election.description,
                "url": election.url,
                "start_datetime": (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
                "end_datetime": (now + datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
                "number_of_seats": str(election.number_of_seats),
                "quorum": str(election.quorum),
                "email_template_id": str(changed_template.pk),
                "subject": "Unsaved changed subject",
                "html_content": "Unsaved changed html",
                "text_content": "Unsaved changed text",
                "candidates-TOTAL_FORMS": "1",
                "candidates-INITIAL_FORMS": "1",
                "candidates-MIN_NUM_FORMS": "0",
                "candidates-MAX_NUM_FORMS": "1000",
                "candidates-0-id": str(candidate.id),
                "candidates-0-freeipa_username": "alice",
                "candidates-0-nominated_by": "bob",
                "candidates-0-description": "",
                "candidates-0-url": "",
                "candidates-0-DELETE": "",
                "groups-TOTAL_FORMS": "0",
                "groups-INITIAL_FORMS": "0",
                "groups-MIN_NUM_FORMS": "0",
                "groups-MAX_NUM_FORMS": "1000",
            },
            follow=False,
        )

        self.assertEqual(save_response.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.name, "Draft renamed")
        self.assertEqual(election.voting_email_template_id, saved_template.pk)
        self.assertEqual(election.voting_email_subject, "Saved subject")
        self.assertEqual(election.voting_email_html, "Saved html")
        self.assertEqual(election.voting_email_text, "Saved text")

    def test_save_draft_keep_existing_does_not_overwrite_email_snapshot(self) -> None:
        now = timezone.now()
        t1 = EmailTemplate.objects.create(
            name="t1",
            subject="Subj 1",
            html_content="<p>HTML 1</p>",
            content="Text 1",
        )
        t2 = EmailTemplate.objects.create(
            name="t2",
            subject="Subj 2",
            html_content="<p>HTML 2</p>",
            content="Text 2",
        )

        election = Election.objects.create(
            name="Draft",
            description="",
            url="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.draft,
            voting_email_template=t1,
            voting_email_subject="Saved subject",
            voting_email_html="Saved html",
            voting_email_text="Saved text",
        )

        Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="bob")
        self._make_eligible(election=election, username="alice")
        self._make_eligible(election=election, username="bob")

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)

        resp = self.client.post(
            reverse("api-election-save-draft", args=[election.id]),
            data={
                "email_save_mode": "keep_existing",
                "name": "Draft renamed",
                "description": election.description,
                "url": election.url,
                "start_datetime": (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
                "end_datetime": (now + datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
                "number_of_seats": str(election.number_of_seats),
                "quorum": str(election.quorum),
                # Intentionally changed email fields; should NOT be persisted.
                "email_template_id": str(t2.pk),
                "subject": "New subject",
                "html_content": "New html",
                "text_content": "New text",
                # Candidate formset: include the single existing candidate.
                "candidates-TOTAL_FORMS": "1",
                "candidates-INITIAL_FORMS": "1",
                "candidates-MIN_NUM_FORMS": "0",
                "candidates-MAX_NUM_FORMS": "1000",
                "candidates-0-id": str(Candidate.objects.get(election=election).id),
                "candidates-0-freeipa_username": "alice",
                "candidates-0-nominated_by": "bob",
                "candidates-0-description": "",
                "candidates-0-url": "",
                "candidates-0-DELETE": "",
                # No exclusion groups.
                "groups-TOTAL_FORMS": "0",
                "groups-INITIAL_FORMS": "0",
                "groups-MIN_NUM_FORMS": "0",
                "groups-MAX_NUM_FORMS": "1000",
            },
            follow=False,
        )

        self.assertEqual(resp.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.name, "Draft renamed")
        self.assertEqual(election.voting_email_template_id, t1.pk)
        self.assertEqual(election.voting_email_subject, "Saved subject")
        self.assertEqual(election.voting_email_html, "Saved html")
        self.assertEqual(election.voting_email_text, "Saved text")

    def test_save_draft_default_overwrites_email_snapshot(self) -> None:
        now = timezone.now()
        t1 = EmailTemplate.objects.create(
            name="t1b",
            subject="Subj 1",
            html_content="<p>HTML 1</p>",
            content="Text 1",
        )

        election = Election.objects.create(
            name="Draft",
            description="",
            url="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.draft,
        )

        Candidate.objects.create(election=election, freeipa_username="alice", nominated_by="bob")
        self._make_eligible(election=election, username="alice")
        self._make_eligible(election=election, username="bob")

        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        # Overwriting the snapshot with custom content needs the system template permission.
        grant_permission("admin", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

        resp = self.client.post(
            reverse("api-election-save-draft", args=[election.id]),
            data={
                "name": election.name,
                "description": election.description,
                "url": election.url,
                "start_datetime": (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
                "end_datetime": (now + datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
                "number_of_seats": str(election.number_of_seats),
                "quorum": str(election.quorum),
                "email_template_id": str(t1.pk),
                "subject": "New subject",
                "html_content": "New html",
                "text_content": "New text",
                # Candidate formset: include the single existing candidate.
                "candidates-TOTAL_FORMS": "1",
                "candidates-INITIAL_FORMS": "1",
                "candidates-MIN_NUM_FORMS": "0",
                "candidates-MAX_NUM_FORMS": "1000",
                "candidates-0-id": str(Candidate.objects.get(election=election).id),
                "candidates-0-freeipa_username": "alice",
                "candidates-0-nominated_by": "bob",
                "candidates-0-description": "",
                "candidates-0-url": "",
                "candidates-0-DELETE": "",
                # No exclusion groups.
                "groups-TOTAL_FORMS": "0",
                "groups-INITIAL_FORMS": "0",
                "groups-MIN_NUM_FORMS": "0",
                "groups-MAX_NUM_FORMS": "1000",
            },
            follow=False,
        )

        self.assertEqual(resp.status_code, 200)
        election.refresh_from_db()
        self.assertEqual(election.voting_email_template_id, t1.pk)
        self.assertEqual(election.voting_email_subject, "New subject")
        self.assertEqual(election.voting_email_html, "New html")
        self.assertEqual(election.voting_email_text, "New text")


class ElectionEditEmailPermissionTests(TestCase):
    """The voting email renders every voter's credential, so rewriting it needs the system template permission."""

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        # A plain account: the live "admin" is a superuser and so holds every permission.
        login_as_freeipa(self.client, "elector")
        self.enterContext(patch_election_groups(_COMMITTEE))
        grant_permission("elector", ASTRA_ADD_ELECTION)
        self.template, _ = EmailTemplate.objects.update_or_create(
            name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME,
            defaults={"subject": "Picked subject", "html_content": "<p>Picked</p>", "content": "Picked text"},
        )

    def _save_new_draft(
        self, *, subject: str, html_content: str, text_content: str, email_template_id: int | None = None
    ):
        now = timezone.now()
        with patch_freeipa_users(make_freeipa_user("elector")):
            return self.client.post(
                reverse("api-election-save-draft", args=[0]),
                data={
                    "name": "Draft",
                    "description": "",
                    "url": "",
                    "start_datetime": (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
                    "end_datetime": (now + datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
                    "number_of_seats": "1",
                    "quorum": "10",
                    "email_template_id": str(email_template_id or self.template.pk),
                    "subject": subject,
                    "html_content": html_content,
                    "text_content": text_content,
                    "candidates-TOTAL_FORMS": "0",
                    "candidates-INITIAL_FORMS": "0",
                    "candidates-MIN_NUM_FORMS": "0",
                    "candidates-MAX_NUM_FORMS": "1000",
                    "groups-TOTAL_FORMS": "0",
                    "groups-INITIAL_FORMS": "0",
                    "groups-MIN_NUM_FORMS": "0",
                    "groups-MAX_NUM_FORMS": "1000",
                },
            )

    def test_election_committee_cannot_write_custom_voting_email_content(self) -> None:
        resp = self._save_new_draft(
            subject="Vote", html_content="<p>Custom {{ credential_public_id }}</p>", text_content="Vote"
        )

        self.assertEqual(resp.status_code, 403)
        self.assertFalse(Election.objects.exists())

    def test_election_committee_can_save_the_credential_templates_content(self) -> None:
        # The editor loads the template's content and posts it back, with browser newline folding.
        resp = self._save_new_draft(
            subject="Picked subject", html_content="<p>Picked</p>\r\n", text_content="Picked text"
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Election.objects.get().voting_email_subject, "Picked subject")

    def test_election_committee_cannot_select_a_template_written_outside_the_system_templates(self) -> None:
        # A Send Mail holder can create any number of ordinary templates; the voting email is not theirs to pick.
        other = EmailTemplate.objects.create(
            name="by-a-send-mail-user", subject="Other subject", html_content="<p>Other</p>", content="Other text"
        )

        for html_content, template_id in (("<p>Other</p>", other.pk), ("", other.pk)):
            with self.subTest(html_content=html_content):
                resp = self._save_new_draft(
                    subject="Other subject" if html_content else "",
                    html_content=html_content,
                    text_content="Other text" if html_content else "",
                    email_template_id=template_id,
                )

                self.assertEqual(resp.status_code, 403)
        self.assertFalse(Election.objects.exists())

    def test_restricted_template_features_are_rejected_at_save_not_at_election_start(self) -> None:
        grant_permission("elector", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

        for source in ('{% include "core/base.html" %}', "{% lorem 100000000 w %}", "{% load cache %}"):
            with self.subTest(source=source):
                resp = self._save_new_draft(subject="Vote", html_content=source, text_content="Vote")

                self.assertEqual(resp.status_code, 400)
                self.assertIn("Template error", " ".join(resp.json()["errors"]["__all__"]))
        self.assertFalse(Election.objects.exists())

    def test_snapshot_that_could_report_who_opened_the_email_is_rejected_at_save(self) -> None:
        grant_permission("elector", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

        for html_content in TRACKING_HTML:
            with self.subTest(html_content=html_content):
                resp = self._save_new_draft(subject="Vote", html_content=html_content, text_content="Vote")

                self.assertEqual(resp.status_code, 400)
                self.assertIn("could report", " ".join(resp.json()["errors"]["__all__"]))
        self.assertFalse(Election.objects.exists())

    def test_system_template_permission_lets_the_committee_write_custom_content(self) -> None:
        grant_permission("elector", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)

        resp = self._save_new_draft(subject="Vote", html_content="<p>Custom</p>", text_content="Vote")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Election.objects.get().voting_email_html, "<p>Custom</p>")
