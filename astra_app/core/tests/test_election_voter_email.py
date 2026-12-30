"""The emails an election manager may send to voters.

An email with a voting credential must never go out with a text that somebody without the system
email template permission wrote or changed.
"""

import datetime
import json
from typing import Any, override
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from post_office.models import Email, EmailTemplate

from core.elections_services.ballots import submit_ballot
from core.models import Candidate, Election, ElectionRoll, FreeIPAPermissionGrant, MailRun, VotingCredential
from core.permissions import ASTRA_ADD_ELECTION, ASTRA_ADD_SEND_MAIL, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
from core.templated_email import EMAIL_LAYOUT_TEMPLATE_NAME
from core.tests.utils_test_data import (
    deliver_mail_runs_inline,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
    seed_row,
)

_FIELDS = ("subject_template", "html_template", "text_template")
_OWN_TEMPLATE_NAMES = ("election-voting-reminder", "election-concluded")


def _content(source: dict[str, Any] | EmailTemplate) -> dict[str, str]:
    """The send API's content fields, from an offered email or a stored template."""
    if isinstance(source, EmailTemplate):
        return dict(zip(_FIELDS, (source.subject, source.html_content, source.content), strict=True))
    return dict(zip(_FIELDS, (source["subject"], source["html_content"], source["text_content"]), strict=True))


@override_settings(ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_LIMIT=1000)
class ElectionVoterEmailTests(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        grant_permission("manager", ASTRA_ADD_ELECTION)
        login_as_freeipa(self.client, "manager")
        users = patch_freeipa_users(
            *(make_freeipa_user(name, email=f"{name}@example.com") for name in ("manager", "alice", "bob"))
        )
        users.start()
        self.addCleanup(users.stop)
        warm_cache = patch("core.freeipa.user.FreeIPAUser.warm_user_cache")
        warm_cache.start()
        self.addCleanup(warm_cache.stop)
        # The seeded layout's logo is in storage, which tests don't have.
        EmailTemplate.objects.filter(name=EMAIL_LAYOUT_TEMPLATE_NAME).update(
            html_content="{% block content %}{% endblock %}"
        )

    def _election(self, status: str = Election.Status.open) -> Election:
        now = timezone.now()
        election = Election.objects.create(
            name=f"Board {status}",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        for username in ("alice", "bob"):
            VotingCredential.objects.create(
                election=election, public_id=f"cred-{election.pk}-{username}", freeipa_username=username, weight=1
            )
            ElectionRoll.objects.create(election=election, freeipa_username=username)
        candidate = seed_row(Candidate, election=election, freeipa_username="carol", nominated_by="nominator")
        submit_ballot(election=election, credential_public_id=f"cred-{election.pk}-bob", ranking=[candidate.id])
        Election.objects.filter(pk=election.pk).update(status=status)
        election.refresh_from_db()
        # Ballot receipts are of no interest here.
        Email.objects.all().delete()
        return election

    def _offered(self, election: Election) -> dict[str, dict[str, Any]]:
        response = self.client.get(reverse("api-election-credential-email-template", args=[election.id]))
        self.assertEqual(response.status_code, 200, response.content)
        return {email["kind"]: email for email in response.json()["emails"]}

    def _send(self, election: Election, **data: object):
        with deliver_mail_runs_inline():
            return self.client.post(
                reverse("api-election-send-mail-credentials", args=[election.id]),
                data=json.dumps({"username": "alice"} | data),
                content_type="application/json",
            )

    def _assert_refused(self, election: Election, status_code: int, **data: object) -> None:
        response = self._send(election, **data)
        self.assertEqual(response.status_code, status_code, response.content)
        self.assertFalse(Email.objects.exists())
        self.assertFalse(MailRun.objects.exists())

    def test_each_of_astras_own_texts_goes_out_unchanged(self) -> None:
        for status, kinds in ((Election.Status.open, {"invitation", "reminder"}), (Election.Status.tallied, {"results"})):
            election = self._election(status)
            offered = self._offered(election)
            self.assertEqual(set(offered), kinds)
            for kind, email in offered.items():
                with self.subTest(kind=kind):
                    # A textarea posts CRLF line ends.
                    content = {field: value.replace("\n", "\r\n") for field, value in _content(email).items()}

                    response = self._send(election, email_template_id=email["template_id"], **content)

                    self.assertEqual(response.status_code, 200, response.content)
                    sent = Email.objects.get()
                    self.assertEqual(sent.to, ["alice@example.com"])
                    if status == Election.Status.open:
                        self.assertIn(f"cred-{election.pk}-alice", sent.html_message)
                    else:
                        self.assertNotIn("cred-", sent.html_message + sent.message)
                        for url in (reverse("election-detail", args=[election.id]), reverse("ballot-verify")):
                            self.assertIn(url, sent.html_message)
                            self.assertIn(url, sent.message)
                    Email.objects.all().delete()

    def test_one_changed_character_is_refused(self) -> None:
        for status in (Election.Status.open, Election.Status.tallied):
            election = self._election(status)
            for kind, email in self._offered(election).items():
                for field in _FIELDS:
                    content = _content(email)
                    content[field] += "."
                    for template_id in (email["template_id"], None):
                        with self.subTest(kind=kind, field=field, template_id=template_id):
                            self._assert_refused(election, 403, email_template_id=template_id, **content)

    def test_another_template_is_refused_even_with_the_same_text(self) -> None:
        election = self._election()
        reminder = self._offered(election)["reminder"]
        copy = EmailTemplate.objects.create(
            name="my-reminder",
            subject=reminder["subject"],
            html_content=reminder["html_content"],
            content=reminder["text_content"],
        )
        receipt = EmailTemplate.objects.get(name=settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME)

        self._assert_refused(election, 403, email_template_id=copy.pk, **_content(copy))
        self._assert_refused(election, 403, email_template_id=receipt.pk, **_content(receipt))
        self._assert_refused(election, 403, **_content(receipt))
        # The id of one of Astra's templates does not lend its text to another.
        self._assert_refused(
            election, 403, email_template_id=self._offered(election)["invitation"]["template_id"], **_content(reminder)
        )
        # A template named instead of its text posted.
        self._assert_refused(election, 400, email_template_id=copy.pk)
        self._assert_refused(election, 400, email_template_id=reminder["template_id"])
        self._assert_refused(election, 400, email_template_id="my-reminder", **_content(reminder))

    def test_only_what_fits_the_status_is_sent(self) -> None:
        open_election = self._election()
        closed = self._election(Election.Status.closed)
        tallied = self._election(Election.Status.tallied)
        credential = EmailTemplate.objects.get(name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME)
        reminder, results = (EmailTemplate.objects.get(name=name) for name in _OWN_TEMPLATE_NAMES)
        self.assertEqual(self._offered(closed), {})

        misfits = [(open_election, results), (closed, results)]
        misfits += [(election, template) for election in (closed, tallied) for template in (credential, reminder)]
        for permitted in (False, True):
            if permitted:
                grant_permission("manager", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)
            for election, template in misfits:
                with self.subTest(permitted=permitted, status=election.status, template=template.name):
                    self._assert_refused(election, 400, email_template_id=template.pk, **_content(template))
        # Nor by its text alone, from a manager without the permission.
        FreeIPAPermissionGrant.objects.filter(permission=ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE).delete()
        self._assert_refused(open_election, 403, **_content(results))

    def test_after_the_close_no_email_names_the_credential(self) -> None:
        grant_permission("manager", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)
        for status in (Election.Status.closed, Election.Status.tallied):
            election = self._election(status)
            for data in (
                {"subject_template": "Yours: {{ credential_public_id }}"},
                {"html_template": '<a href="{{ vote_url_with_credential_fragment }}">vote</a>'},
                {"text_template": "{% if credential_public_id %}{{ credential_public_id }}{% endif %}"},
            ):
                with self.subTest(status=status, data=data):
                    self._assert_refused(election, 400, **data)

        response = self._send(election, subject_template="The count", text_template="It is done, {{ full_name }}.")

        self.assertEqual(response.status_code, 200, response.content)

    def test_without_a_text_a_closed_election_never_sends_the_invitation(self) -> None:
        self._assert_refused(self._election(Election.Status.closed), 400)
        tallied = self._election(Election.Status.tallied)

        response = self._send(tallied)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn("credential", Email.objects.get().subject.lower())

    def test_a_template_missing_from_the_database_is_neither_offered_nor_sent(self) -> None:
        election = self._election()
        reminder = EmailTemplate.objects.get(name="election-voting-reminder")
        content = _content(reminder)
        template_id = reminder.pk
        reminder.delete()

        self.assertEqual(set(self._offered(election)), {"invitation"})
        self._assert_refused(election, 403, **content)
        self._assert_refused(election, 403, email_template_id=template_id, **content)

    def _store(self, name: str, html_content: str) -> dict[str, object]:
        """Reword a stored email as an operator would, and return what the dialog posts for it."""
        template = EmailTemplate.objects.get(name=name)
        template.html_content = html_content
        template.save(update_fields=["html_content"])
        return {"email_template_id": template.pk, **_content(template)}

    def test_a_text_built_on_an_editable_template_is_refused(self) -> None:
        election = self._election()
        EmailTemplate.objects.create(name="election-look", html_content="<p>Anyone's words</p>")
        layout = EmailTemplate.objects.get(name=EMAIL_LAYOUT_TEMPLATE_NAME)
        Election.objects.filter(pk=election.pk).update(name="election-look")
        for source, layout_html in (
            ('{% extends "election-look" %}', None),
            # Through a protected parent, by a variable the manager sets, and by a filter.
            (f'{{% extends "{EMAIL_LAYOUT_TEMPLATE_NAME}" %}}', '{% extends "election-look" %}'),
            ("{% extends election_name %}", None),
            (f'{{% extends "{EMAIL_LAYOUT_TEMPLATE_NAME}"|cut:"-"|default:"x" %}}', None),
        ):
            with self.subTest(source=source, layout=layout_html):
                if layout_html is not None:
                    EmailTemplate.objects.filter(pk=layout.pk).update(html_content=layout_html)
                data = self._store("election-voting-reminder", source)

                self._assert_refused(election, 403, **data)
                self.assertIn("extends", self._send(election, **data).json()["error"])
                EmailTemplate.objects.filter(pk=layout.pk).update(html_content=layout.html_content)

    def test_no_stored_text_can_include_another_template(self) -> None:
        # `{% include %}` would load any stored template without `{% extends %}`; the engine for
        # operator texts has no such tag, so it needs no parent rule of its own.
        EmailTemplate.objects.create(name="election-look", html_content="<p>Anyone's words</p>")
        include = '{% include "election-look" %}'
        layout = EmailTemplate.objects.get(name=EMAIL_LAYOUT_TEMPLATE_NAME)
        election = self._election()
        for source, layout_html in (
            (include, None),
            (f"{{% if False %}}{include}{{% endif %}}", None),
            (f'{{% with a="b" %}}{{% for x in a %}}{include}{{% endfor %}}{{% endwith %}}', None),
            ('{% include "election-voting-reminder" %}', None),
            (f'{{% extends "{EMAIL_LAYOUT_TEMPLATE_NAME}" %}}', f"{{% block content %}}{include}{{% endblock %}}"),
        ):
            with self.subTest(source=source, layout=layout_html):
                if layout_html is not None:
                    EmailTemplate.objects.filter(pk=layout.pk).update(html_content=layout_html)
                data = self._store("election-voting-reminder", source)

                self._assert_refused(election, 400, **data)
                EmailTemplate.objects.filter(pk=layout.pk).update(html_content=layout.html_content)

    def test_the_system_template_permission_allows_any_parent(self) -> None:
        grant_permission("manager", ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE)
        EmailTemplate.objects.create(name="election-look", html_content="<p>Ours</p>")
        election = self._election()

        response = self._send(election, **self._store("election-voting-reminder", '{% extends "election-look" %}'))

        self.assertEqual(response.status_code, 200, response.content)

    def test_the_saved_email_and_the_empty_post_are_checked_for_their_parents_too(self) -> None:
        EmailTemplate.objects.create(name="election-look", html_content="<p>Anyone's words</p>")
        source = '{% extends "election-look" %}'
        election = self._election()
        Election.objects.filter(pk=election.pk).update(voting_email_html=source)
        self._assert_refused(election, 403, html_template=source)

        self._store(settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME, source)
        self._assert_refused(election, 403)

        tallied = self._election(Election.Status.tallied)
        self._store("election-concluded", source)
        self._assert_refused(tallied, 403)

    def test_a_stored_text_that_loads_a_remote_image_is_not_sent(self) -> None:
        image = '<img src="https://tracker.example/{{ username }}.png">'
        tallied = self._election(Election.Status.tallied)
        self._store("election-concluded", image)
        self._assert_refused(tallied, 400)

        election = self._election()
        self._store(settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME, image)
        self._assert_refused(election, 400)

    def test_a_missing_inline_image_does_not_stop_a_stored_text(self) -> None:
        tallied = self._election(Election.Status.tallied)
        self._store("election-concluded", "<img src=\"{% inline_image 'mail-images/absent.png' %}\">")

        response = self._send(tallied)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Email.objects.count(), 1)

    def test_the_reminder_reaches_only_those_who_have_not_voted(self) -> None:
        election = self._election()
        reminder = self._offered(election)["reminder"]

        response = self._send(
            election,
            username="",
            pending_voters_only=True,
            email_template_id=reminder["template_id"],
            **_content(reminder),
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([email.to for email in Email.objects.all()], [["alice@example.com"]])

    def test_only_managers_are_told_how_many_voters_have_not_voted(self) -> None:
        election = self._election()
        url = reverse("api-election-detail-page", args=[election.id])

        managed = self.client.get(url).json()["election"]
        login_as_freeipa(self.client, "alice")
        voters = self.client.get(url).json()["election"]

        self.assertEqual((managed["pending_voter_count"], managed["can_edit_system_templates"]), (1, False))
        self.assertNotIn("pending_voter_count", voters)
        Election.objects.filter(pk=election.pk).update(status=Election.Status.closed)
        login_as_freeipa(self.client, "manager")
        self.assertIsNone(self.client.get(url).json()["election"]["pending_voter_count"])

    def test_extending_and_concluding_email_nobody(self) -> None:
        election = self._election()
        new_end = (election.end_datetime + datetime.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M")

        for route, data in (
            ("api-election-extend-end", {"end_datetime": new_end}),
            ("api-election-conclude", {}),
        ):
            with self.subTest(route=route), self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse(route, args=[election.id]),
                    data=json.dumps({"confirm": election.name} | data),
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)

        election.refresh_from_db()
        self.assertEqual(election.status, Election.Status.tallied)
        self.assertFalse(Email.objects.exists())
        self.assertFalse(MailRun.objects.exists())

    def test_the_reminder_and_results_templates_are_protected(self) -> None:
        grant_permission("manager", ASTRA_ADD_SEND_MAIL)
        other = EmailTemplate.objects.create(name="other", subject="S", content="T", html_content="<p>T</p>")
        mine = {"subject": "Mine", "html_content": "<p>Mine</p>", "text_content": "Mine"}

        for name in _OWN_TEMPLATE_NAMES:
            template = EmailTemplate.objects.get(name=name)
            edit_url = reverse("api-email-template-edit", kwargs={"template_id": template.pk})
            with self.subTest(name=name):
                self.assertEqual(self.client.post(edit_url, mine).status_code, 403)
                self.assertEqual(self.client.post(edit_url, mine | {"name": "renamed"}).status_code, 403)
                self.assertEqual(
                    self.client.post(
                        reverse("api-email-template-delete", kwargs={"template_id": template.pk})
                    ).status_code,
                    400,
                )
                template.refresh_from_db()
                self.assertNotEqual(template.subject, "Mine")

                # Even where the row is gone, only the permission can put a text under its name.
                template.delete()
                self.assertEqual(
                    self.client.post(reverse("api-email-template-create"), mine | {"name": name}).status_code, 403
                )
                rename_url = reverse("api-email-template-edit", kwargs={"template_id": other.pk})
                self.assertEqual(self.client.post(rename_url, mine | {"name": name}).status_code, 403)
                self.assertFalse(EmailTemplate.objects.filter(name=name).exists())

    def test_the_reminder_cannot_be_saved_as_a_drafts_voting_email(self) -> None:
        # The draft editor keeps its narrower rule: an invitation must carry the credential.
        now = timezone.now()
        draft = Election.objects.create(
            name="Draft", start_datetime=now, end_datetime=now + datetime.timedelta(days=1), number_of_seats=1
        )
        formsets = {
            f"{prefix}-{name}": "0"
            for prefix in ("candidates", "groups")
            for name in ("TOTAL_FORMS", "INITIAL_FORMS", "MIN_NUM_FORMS")
        }

        for name in _OWN_TEMPLATE_NAMES:
            template = EmailTemplate.objects.get(name=name)
            with self.subTest(name=name):
                response = self.client.post(
                    reverse("api-election-save-draft", args=[draft.id]),
                    formsets
                    | {
                        "name": "Draft",
                        "email_template_id": template.pk,
                        "subject": template.subject,
                        "html_content": template.html_content,
                        "text_content": template.content,
                    },
                )
                self.assertEqual(response.status_code, 403, response.content)
