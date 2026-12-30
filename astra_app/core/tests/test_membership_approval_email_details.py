import datetime
import importlib
from typing import Any
from unittest.mock import patch
from urllib.parse import urlencode

from django.apps import apps
from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from post_office.models import Email, EmailTemplate

from core.freeipa.user import FreeIPAUser
from core.membership_request_workflow import approve_membership_request
from core.models import MembershipRequest, Organization
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL
from core.templated_email import queue_templated_email, validate_email_template_sources
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)

_BASE = "https://accounts.example.org"
_FIRST_APPROVAL = datetime.datetime(2090, 3, 6, 12, tzinfo=datetime.UTC)
_RENEWAL_APPROVAL = datetime.datetime(2091, 3, 1, 12, tzinfo=datetime.UTC)
_CLOSING_FOR_RENEWALS = "Thanks again for being part of the AlmaLinux OS Foundation."


def _user(username: str = "alice", name: str = "Alice O'Hara & Co") -> FreeIPAUser:
    data = {"uid": [username], "mail": [f"{username}@example.org"]}
    if name:
        data["displayname"] = [name]
    return FreeIPAUser(username, data)


@override_settings(PUBLIC_BASE_URL=_BASE)
class ApprovalEmailDetailTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_membership_type("individual", acceptance_template=self._template("individual"))
        for patcher in (
            patch(
                "core.membership_request_workflow.missing_required_agreements_for_user_in_group",
                autospec=True,
                return_value=[],
            ),
            patch.object(FreeIPAUser, "add_to_group", autospec=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _template(code: str) -> EmailTemplate:
        return EmailTemplate.objects.get(name=f"membership-request-approved-{code}")

    def _approve(
        self, decided_at: datetime.datetime, *, user: FreeIPAUser, organization: Organization | None = None
    ) -> Email:
        request = MembershipRequest.objects.create(
            requested_username="" if organization else user.username,
            requested_organization=organization,
            membership_type_id="gold" if organization else "individual",
        )
        # The term starts when the approval is recorded, so the clock is set rather than `decided_at`.
        with patch_freeipa_users(user), patch("django.utils.timezone.now", return_value=decided_at):
            approve_membership_request(membership_request=request, actor_username="reviewer", send_approved_email=True)
        return Email.objects.order_by("-pk")[0]

    def test_an_approval_greets_by_name_and_says_what_was_granted(self) -> None:
        email = self._approve(_FIRST_APPROVAL, user=_user())

        profile = f"{_BASE}{reverse('user-profile', args=['alice'])}"
        self.assertIn("Hi there, Alice O'Hara &amp; Co!", email.html_message)
        self.assertIn(
            "has been approved. Your Individual membership runs from Mar 6, 2090 to Mar 6, 2091, "
            f'and you can find it on <a href="{profile}"',
            email.html_message,
        )
        self.assertIn(">your profile</a> any time you like.</p>", email.html_message)
        self.assertIn("Hi there, Alice O'Hara & Co!", email.message)
        self.assertIn(
            "has been approved. Your Individual membership runs from Mar 6, 2090 to Mar 6, 2091, "
            f"and you can find it on [your profile]({profile}) any time you like.",
            email.message,
        )
        self.assertIn("welcome to the AlmaLinux OS Foundation", email.message)

    def test_a_renewal_gives_the_new_end_and_does_not_welcome_anyone_again(self) -> None:
        self._approve(_FIRST_APPROVAL, user=_user())

        email = self._approve(_RENEWAL_APPROVAL, user=_user())

        self.assertEqual(email.subject, "Membership Renewal Approved!")
        for body in (email.message, email.html_message):
            self.assertIn("Your Individual membership runs from Mar 6, 2090 to Mar 5, 2092, and you can find it", body)
            self.assertIn(_CLOSING_FOR_RENEWALS, body)
            self.assertNotIn("welcome to the AlmaLinux", body)

    def test_an_organization_approval_and_renewal_name_it_and_link_its_page(self) -> None:
        organization = Organization.objects.create(name="Barnes & Sons", representative="bob")
        page = f"{_BASE}{reverse('organization-detail', args=[organization.pk])}"

        approval = self._approve(_FIRST_APPROVAL, user=_user("bob"), organization=organization)

        sentence = "The Gold Sponsor membership for Barnes & Sons runs from Mar 6, 2090 to Mar 6, 2091"
        self.assertIn(
            f"sponsorship shortly! {sentence}, and you can find it on [the organization's page]({page}) "
            "any time you like.",
            approval.message,
        )
        self.assertIn(sentence.replace("&", "&amp;"), approval.html_message)
        self.assertIn(f'<a href="{page}"', approval.html_message)

        renewal = self._approve(_RENEWAL_APPROVAL, user=_user("bob"), organization=organization)

        self.assertIn(
            "has been renewed! It runs from Mar 6, 2090 to Mar 5, 2092, and you can find it on "
            f"[the organization's page]({page}) any time you like.",
            renewal.message,
        )
        self.assertIn(f'<a href="{page}"', renewal.html_message)

    def test_a_custom_approval_email_is_prefilled_with_the_same_details(self) -> None:
        for permission in (ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL):
            grant_permission("reviewer", permission)
        request = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        # The layout's logo is not in the test storage, which a preview refuses.
        EmailTemplate.objects.filter(name="email-layout").update(html_content="{% block content %}{% endblock %}")

        with patch_freeipa_users(_user("reviewer"), _user()), patch(
            "core.freeipa.user.FreeIPAUser.all", autospec=True, return_value=[]
        ), patch("core.freeipa.group.FreeIPAGroup.all", autospec=True, return_value=[]):
            login_as_freeipa(self.client, "reviewer")
            approved = self.client.post(
                reverse("api-membership-request-approve", args=[request.pk]), data={"custom_email": "1"}
            )
            handoff = approved.json()["send_mail"]
            query = {key: handoff[key] for key in ("type", "to", "template", "action_status")} | handoff["context"]
            page = self.client.get(f"{reverse('api-send-mail-detail')}?{urlencode(query)}")

        self.assertEqual(page.json()["compose"]["check"]["unknown_variables"], [])
        preview = page.json()["compose"]["preview"]
        start = handoff["context"]["membership_start_date"]
        end = handoff["context"]["membership_end_date"]
        for body in (preview["text"], preview["html"]):
            self.assertIn(f"Your Individual membership runs from {start} to {end}, and you can find it", body)

    def _send_individual(self, **dates: str) -> Email:
        return queue_templated_email(
            recipients=["alice@example.org"],
            sender=settings.DEFAULT_FROM_EMAIL,
            template_name="membership-request-approved-individual",
            context={"username": "alice", "full_name": "Alice", "membership_type": "Individual", **dates},
        )

    def test_the_sentence_reads_properly_when_dates_are_missing(self) -> None:
        open_ended = self._send_individual(membership_start_date="Mar 6, 2090", membership_url=f"{_BASE}/user/alice/")
        by_hand = self._send_individual()

        self.assertIn("runs from Mar 6, 2090, and you can find it", open_ended.message)
        for body in (by_hand.message, by_hand.html_message):
            self.assertNotIn("runs from", body)
            self.assertIn("has been approved.", body)


    def test_the_changed_templates_can_still_be_saved_in_the_editor(self) -> None:
        # The layout's logo is not in the test storage, which the check refuses.
        EmailTemplate.objects.filter(name="email-layout").update(html_content="{% block content %}{% endblock %}")
        for template in EmailTemplate.objects.filter(name__contains="approved"):
            with self.subTest(name=template.name):
                validate_email_template_sources(
                    name=template.name,
                    subject=template.subject,
                    html_content=template.html_content,
                    text_content=template.content,
                )


class ApprovalEmailMigrationTests(TestCase):
    def _reword(self) -> None:
        migration: Any = importlib.import_module("core.migrations.0154_approval_email_details")
        migration.reword(apps, None)

    def test_reworded_sentences_stay_while_seeded_ones_in_the_same_template_change(self) -> None:
        reworded, closing = "Your renewal went through.", "Thanks again, and welcome to the AlmaLinux OS Foundation."
        renewal = EmailTemplate.objects.get(name="membership-renewal-approved")
        renewal.html_content = f"<p>{reworded}</p>\n<p>{closing}</p>"
        renewal.content = f"{reworded}\n\n{closing}\n"
        renewal.save()
        # Only the text part of this one was reworded: changing the HTML alone would leave the two disagreeing.
        individual = EmailTemplate.objects.get(name="membership-request-approved-individual")
        individual.html_content = "<p>Hi there, {{ username }}!</p>"
        individual.content = "Hi {{ username }}!"
        individual.save()

        self._reword()

        renewal.refresh_from_db()
        self.assertEqual(renewal.html_content, f"<p>{reworded}</p>\n<p>{_CLOSING_FOR_RENEWALS}</p>")
        self.assertEqual(renewal.content, f"{reworded}\n\n{_CLOSING_FOR_RENEWALS}\n")
        individual.refresh_from_db()
        self.assertEqual(individual.html_content, "<p>Hi there, {{ username }}!</p>")
        self.assertEqual(individual.content, "Hi {{ username }}!")

    def test_running_again_changes_nothing(self) -> None:
        before = {t.name: (t.html_content, t.content) for t in EmailTemplate.objects.all()}

        self._reword()

        self.assertEqual({t.name: (t.html_content, t.content) for t in EmailTemplate.objects.all()}, before)
