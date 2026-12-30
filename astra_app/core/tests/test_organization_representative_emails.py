"""Both people hear about every change of an organization's representative, from whichever path made it."""

from unittest.mock import patch

from django.conf import settings
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from post_office.models import Email, EmailTemplate
from tablib import Dataset

from core.freeipa.user import FreeIPAUser
from core.models import Organization
from core.organization_claim import make_organization_claim_token
from core.organization_csv_import import OrganizationCSVImportResource
from core.organization_representative_transition import apply_organization_representative_transition
from core.permissions import (
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_MEMBERSHIP,
    ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE,
)
from core.templated_email import EMAIL_LAYOUT_TEMPLATE_NAME
from core.tests.utils_test_data import (
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)

_ADDED = "You now represent Acme"
_REMOVED = "You no longer represent Acme"

_CONTACTS = {
    "name": "Acme",
    "business_contact_name": "Biz",
    "business_contact_email": "biz@acme.example",
    "website": "https://acme.example/",
    "country_code": "US",
}


def _user(username: str, *, email: str | None = "", groups: list[str] | None = None) -> FreeIPAUser:
    return make_freeipa_user(username, email=f"{username}@example.org" if email == "" else email, groups=groups)


def _sent() -> dict[str, str]:
    """Each queued email's subject by recipient."""
    return {address: email.subject for email in Email.objects.all() for address in email.to}


class RepresentativeEmailTests(TestCase):
    def setUp(self) -> None:
        ensure_core_categories()
        self.users = patch_freeipa_users(
            _user("committee"), _user("bob"), _user("carol"), _user("noaddress", email=None),
            _user("admin", groups=["admins"]),
        )
        self.users.start()
        self.addCleanup(self.users.stop)
        for patcher in (
            patch("core.views_organizations.block_action_without_coc", return_value=None),
            patch("core.views_organizations.block_action_without_country_code", return_value=None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _organization(self, representative: str = "bob") -> Organization:
        return Organization.objects.create(representative=representative, **_CONTACTS)

    def _edit(self, organization: Organization, representative: str, **changes: str) -> None:
        grant_permission("committee", ASTRA_CHANGE_MEMBERSHIP)
        login_as_freeipa(self.client, "committee")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("api-organization-edit", args=[organization.pk]),
                {**_CONTACTS, **changes, "representative": representative},
            )
        self.assertEqual(response.status_code, 200, response.content)

    def test_a_committee_edit_tells_both_people_without_naming_the_other(self) -> None:
        organization = self._organization()

        self._edit(organization, "carol")

        self.assertEqual(_sent(), {"carol@example.org": _ADDED, "bob@example.org": _REMOVED})
        by_recipient = {email.to[0]: email for email in Email.objects.all()}
        added, removed = by_recipient["carol@example.org"], by_recipient["bob@example.org"]
        page = reverse("organization-detail", args=[organization.pk])
        for body in (added.message, added.html_message):
            self.assertIn(page, body)
            self.assertIn("vote and sign", body)
            self.assertNotIn("bob", body)
        for body in (removed.message, removed.html_message):
            self.assertIn(settings.MEMBERSHIP_COMMITTEE_EMAIL, body)
            self.assertNotIn("carol", body)

    def test_a_save_that_keeps_the_representative_sends_nothing(self) -> None:
        organization = self._organization()

        self._edit(organization, "bob", business_contact_name="Someone else")

        self.assertEqual(_sent(), {})

    def test_clearing_the_representative_tells_only_the_old_one(self) -> None:
        self._edit(self._organization(), "")

        self.assertEqual(_sent(), {"bob@example.org": _REMOVED})

    def test_an_account_without_an_address_or_gone_is_skipped_and_logged(self) -> None:
        for old_representative in ("noaddress", "deleted-account"):
            with self.subTest(old_representative=old_representative):
                Email.objects.all().delete()
                Organization.objects.all().delete()
                organization = self._organization(old_representative)

                with self.assertLogs("core.organization_representative_transition", "WARNING") as logs:
                    self._edit(organization, "carol")

                self.assertEqual(_sent(), {"carol@example.org": _ADDED})
                self.assertIn(old_representative, "\n".join(logs.output))

    def test_a_mail_failure_keeps_the_change(self) -> None:
        organization = self._organization()

        with (
            patch(
                "core.organization_representative_transition.queue_templated_email",
                side_effect=RuntimeError("mail is down"),
            ),
            self.assertLogs("core.organization_representative_transition", "ERROR"),
        ):
            self._edit(organization, "carol")

        organization.refresh_from_db()
        self.assertEqual(organization.representative, "carol")

    def test_a_rolled_back_change_sends_nothing(self) -> None:
        organization = self._organization()

        def persist_and_fail(locked_organization: Organization) -> None:
            locked_organization.save()
            raise IntegrityError("boom")

        with self.captureOnCommitCallbacks(execute=True), self.assertRaises(IntegrityError):
            apply_organization_representative_transition(
                organization_id=organization.pk,
                new_representative="carol",
                caller_label="test",
                actor_username="committee",
                persist_changes=persist_and_fail,
            )

        self.assertEqual(_sent(), {})

    def test_a_claim_tells_the_new_representative(self) -> None:
        organization = self._organization("")
        login_as_freeipa(self.client, "carol")

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("api-organization-claim", args=[make_organization_claim_token(organization)])
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(_sent(), {"carol@example.org": _ADDED})

    def test_the_admin_tells_both_people_on_a_change_and_the_new_one_on_creation(self) -> None:
        login_as_freeipa(self.client, "admin")
        payload = {
            **_CONTACTS,
            "memberships-TOTAL_FORMS": "0",
            "memberships-INITIAL_FORMS": "0",
            "memberships-MIN_NUM_FORMS": "0",
            "memberships-MAX_NUM_FORMS": "1000",
        }

        # The representative choices of the admin form.
        everybody = patch("core.freeipa.user.FreeIPAUser.all", return_value=[_user("bob"), _user("carol")])

        with everybody, self.captureOnCommitCallbacks(execute=True):
            created = self.client.post(
                reverse("admin:core_organization_add"), {**payload, "representative": "bob"}
            )
        self.assertEqual(created.status_code, 302)
        organization = Organization.objects.get()
        self.assertEqual(_sent(), {"bob@example.org": _ADDED})

        Email.objects.all().delete()
        with everybody, self.captureOnCommitCallbacks(execute=True):
            changed = self.client.post(
                reverse("admin:core_organization_change", args=[organization.pk]),
                {**payload, "representative": "carol"},
            )
        self.assertEqual(changed.status_code, 302)
        self.assertEqual(_sent(), {"carol@example.org": _ADDED, "bob@example.org": _REMOVED})

    def test_creating_tells_somebody_the_committee_names_and_not_the_creator(self) -> None:
        grant_permission("committee", ASTRA_ADD_MEMBERSHIP)
        for actor, representative, expected in (
            ("committee", "carol", {"carol@example.org": _ADDED}),
            # A blank choice makes the committee member the representative.
            ("committee", "", {}),
            ("bob", None, {}),
        ):
            with self.subTest(actor=actor, representative=representative):
                Email.objects.all().delete()
                Organization.objects.all().delete()
                login_as_freeipa(self.client, actor)
                data = dict(_CONTACTS)
                if representative is not None:
                    data["representative"] = representative

                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(reverse("api-organization-create"), data)

                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(_sent(), expected)

    def test_the_templates_can_be_saved_unchanged_in_the_template_editor(self) -> None:
        for permission in (ASTRA_ADD_SEND_MAIL, ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE):
            grant_permission("committee", permission)
        login_as_freeipa(self.client, "committee")
        # The migrated layout embeds the logo by this environment's media URL, which the editor refuses here.
        EmailTemplate.objects.filter(name=EMAIL_LAYOUT_TEMPLATE_NAME).update(
            html_content="{% block content %}{% endblock %}"
        )

        for name in (
            settings.ORGANIZATION_REPRESENTATIVE_ADDED_EMAIL_TEMPLATE_NAME,
            settings.ORGANIZATION_REPRESENTATIVE_REMOVED_EMAIL_TEMPLATE_NAME,
        ):
            template = EmailTemplate.objects.get(name=name)
            response = self.client.post(
                reverse("api-email-template-edit", args=[template.pk]),
                {"subject": template.subject, "text_content": template.content, "html_content": template.html_content},
            )

            self.assertEqual(response.status_code, 200, response.content)

    def test_an_import_sends_nothing(self) -> None:
        # One import can name many representatives; it must not turn into a mass mail.
        dataset = Dataset(headers=["name", "business_contact_name", "business_contact_email",
                                   "pr_marketing_contact_name", "pr_marketing_contact_email",
                                   "technical_contact_name", "technical_contact_email", "website",
                                   "website_logo", "country_code", "representative_username"])
        for name, representative in (("Acme", "bob"), ("Own Org", "committee")):
            contact = ["Contact", "contact@example.com"] * 3
            dataset.append([name, *contact, "https://example.com", "https://example.com/l", "US", representative])

        with (
            patch("core.organization_csv_import.FreeIPAUser.all", return_value=[]),
            self.captureOnCommitCallbacks(execute=True),
        ):
            result = OrganizationCSVImportResource(actor_username="committee").import_data(
                dataset, dry_run=False, raise_errors=True
            )

        self.assertFalse(result.has_errors())
        self.assertEqual(Organization.objects.count(), 2)
        self.assertEqual(_sent(), {})
