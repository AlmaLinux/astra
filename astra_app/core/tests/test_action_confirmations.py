"""Actions that move on to another page say there what they did, once."""

import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import EmailTemplate

from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.group import FreeIPAGroup
from core.models import Election, Organization
from core.organization_claim import make_organization_claim_token
from core.permissions import (
    ASTRA_ADD_ELECTION,
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_MEMBERSHIP,
)
from core.tests.utils_test_data import (
    ensure_core_categories,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_election_groups,
    patch_freeipa_groups,
    patch_freeipa_users,
)

_CONTACTS = {
    "business_contact_name": "Business",
    "business_contact_email": "business@example.com",
    "pr_marketing_contact_name": "Marketing",
    "pr_marketing_contact_email": "marketing@example.com",
    "website_logo": "https://example.com/logo-options",
    "website": "https://example.com/",
    "country_code": "US",
}


class _ActionTestCase(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        self.enterContext(
            patch_freeipa_users(*(make_freeipa_user(name) for name in ("alice", "carol", "reviewer")))
        )
        for blocker in ("block_action_without_coc", "block_action_without_country_code"):
            self.enterContext(patch(f"core.views_organizations.{blocker}", return_value=None))
        login_as_freeipa(self.client, "reviewer")

    def _said_on(self, url: str) -> list[str]:
        """The messages the page at `url` shows."""
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return [str(message) for message in response.context["messages"]]

    def assertSaidOnce(self, url: str, message: str) -> None:
        self.assertEqual(self._said_on(url), [message])
        self.assertEqual(self._said_on(url), [])


class OrganizationConfirmationTests(_ActionTestCase):
    def setUp(self) -> None:
        super().setUp()
        for permission in (ASTRA_ADD_MEMBERSHIP, ASTRA_CHANGE_MEMBERSHIP, "astra.delete_membership"):
            grant_permission("reviewer", permission)
        self.organization = Organization.objects.create(name="AlmaLinux", representative="alice", **_CONTACTS)
        self.detail_url = reverse("organization-detail", args=[self.organization.pk])

    def _edit(self, **changes: str):
        data = {**_CONTACTS, "name": "AlmaLinux", "representative": "alice", **changes}
        return self.client.post(reverse("api-organization-edit", args=[self.organization.pk]), data=data)

    def test_create(self) -> None:
        data = {**_CONTACTS, "name": "New Org", "representative": "carol"}

        response = self.client.post(reverse("api-organization-create"), data=data)

        self.assertEqual(response.status_code, 200)
        self.assertSaidOnce(
            reverse("organization-detail", args=[response.json()["id"]]), "Organization created."
        )

    def test_refused_create_says_nothing(self) -> None:
        response = self.client.post(reverse("api-organization-create"), data={"name": ""})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._said_on(self.detail_url), [])

    def test_edit_of_details(self) -> None:
        self.assertEqual(self._edit(name="AlmaLinux OS").status_code, 200)

        self.assertSaidOnce(self.detail_url, "Details saved.")

    def test_the_line_stands_above_the_organization_name(self) -> None:
        self.assertEqual(self._edit().status_code, 200)

        page = self.client.get(self.detail_url).content.decode()

        self.assertLess(page.index("Details saved."), page.index("<h1"))
        self.assertEqual(page.count("Details saved."), 1)

    def test_new_representative(self) -> None:
        self.assertEqual(self._edit(representative="carol").status_code, 200)

        self.assertSaidOnce(self.detail_url, "carol now represents AlmaLinux.")

    def test_representative_cleared(self) -> None:
        self.assertEqual(self._edit(representative="").status_code, 200)

        self.assertSaidOnce(self.detail_url, "AlmaLinux has no representative now.")

    def test_details_and_representative_are_one_message(self) -> None:
        self.assertEqual(self._edit(name="AlmaLinux OS", representative="carol").status_code, 200)

        self.assertSaidOnce(self.detail_url, "Details saved. carol now represents AlmaLinux OS.")

    def test_committee_member_handing_over_their_own_organization_is_told_on_its_page(self) -> None:
        self.organization.representative = "reviewer"
        self.organization.save()

        self.assertEqual(self._edit(representative="carol").status_code, 200)

        self.assertSaidOnce(self.detail_url, "carol now represents AlmaLinux.")

    def test_refused_edit_says_nothing(self) -> None:
        self.assertEqual(self._edit(name="").status_code, 400)

        self.assertEqual(self._said_on(self.detail_url), [])

    def test_claim_names_the_organization_as_text(self) -> None:
        organization = Organization.objects.create(name="<b>Claimable</b>")
        login_as_freeipa(self.client, "carol")

        response = self.client.post(
            reverse("api-organization-claim", args=[make_organization_claim_token(organization)])
        )

        self.assertEqual(response.status_code, 200)
        page = self.client.get(reverse("organization-detail", args=[organization.pk]))
        self.assertContains(page, "You now represent &lt;b&gt;Claimable&lt;/b&gt;.", count=1)
        self.assertNotContains(page, "<b>Claimable</b>")

    def test_delete_names_the_organization_as_text(self) -> None:
        self.organization.name = "<i>Gone</i>"
        self.organization.representative = ""
        self.organization.save()

        response = self.client.post(reverse("api-organization-delete", args=[self.organization.pk]))

        self.assertEqual(response.status_code, 200)
        page = self.client.get(reverse("organizations"))
        self.assertContains(page, "&lt;i&gt;Gone&lt;/i&gt; was deleted.", count=1)
        self.assertNotContains(page, "<i>Gone</i>")

    def test_refused_delete_says_nothing(self) -> None:
        login_as_freeipa(self.client, "carol")
        response = self.client.post(reverse("api-organization-delete", args=[self.organization.pk]))

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._said_on(reverse("organizations")), [])


class GroupConfirmationTests(_ActionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.group = FreeIPAGroup(
            "infra",
            {"cn": ["infra"], "member_user": ["reviewer"], "membermanager_user": ["reviewer"], "objectclass": ["fasgroup"]},
        )
        self.enterContext(patch_freeipa_groups(self.group))
        self.enterContext(patch("core.views_groups.required_agreements_for_group", return_value=[]))
        self.detail_url = reverse("group-detail", args=["infra"])

    def _save(self, **fields: str):
        return self.client.put(
            reverse("api-group-edit", args=["infra"]), data=fields, content_type="application/json"
        )

    def test_edit(self) -> None:
        with patch.object(FreeIPAGroup, "save"):
            self.assertEqual(self._save(description="Infrastructure").status_code, 200)

        self.assertSaidOnce(self.detail_url, "Group saved.")

    def test_edit_freeipa_refuses_says_nothing(self) -> None:
        with patch.object(FreeIPAGroup, "save", side_effect=FreeIPAOperationFailed("No.")):
            self.assertEqual(self._save(description="Infrastructure").status_code, 400)

        self.assertEqual(self._said_on(self.detail_url), [])

    def test_member_actions_leave_nothing_for_the_next_page(self) -> None:
        """The group's page stays and says it itself."""
        with (
            patch.object(FreeIPAGroup, "add_member"),
            patch("core.views_groups.missing_required_agreements_for_user_in_group", return_value=[]),
        ):
            response = self.client.post(
                reverse("api-group-action", args=["infra"]),
                data={"action": "add_member", "username": "carol"},
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._said_on(self.detail_url), [])


class EmailTemplateConfirmationTests(_ActionTestCase):
    """The editor moves on after creating or deleting; other callers of the same APIs stay."""

    def setUp(self) -> None:
        super().setUp()
        grant_permission("reviewer", ASTRA_ADD_SEND_MAIL)
        self.list_url = reverse("email-templates")

    def _create(self, **extra: str):
        data = {"name": "<news>", "subject": "Hi", "text_content": "Hi", "html_content": "<p>Hi</p>", **extra}
        response = self.client.post(reverse("api-email-template-create"), data=data)
        self.assertEqual(response.status_code, 200)
        return response.json()["id"]

    def test_create_from_the_editor(self) -> None:
        template_id = self._create(announce="1")

        page = self.client.get(reverse("email-template-edit", args=[template_id]))

        self.assertContains(page, "Template &lt;news&gt; created.", count=1)
        self.assertEqual(self._said_on(self.list_url), [])

    def test_save_as_on_a_compose_card_and_later_saves_leave_nothing(self) -> None:
        template_id = self._create()
        response = self.client.post(
            reverse("api-email-template-edit", args=[template_id]),
            data={"subject": "Hi", "text_content": "Hi", "html_content": "<p>Hi</p>", "announce": "1"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._said_on(self.list_url), [])

    def test_delete_from_the_editor(self) -> None:
        template = EmailTemplate.objects.create(name="old-news")

        response = self.client.post(
            reverse("api-email-template-delete", args=[template.pk]), data={"announce": "1"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertSaidOnce(self.list_url, "Deleted template: old-news.")

    def test_delete_from_the_list_leaves_nothing(self) -> None:
        template = EmailTemplate.objects.create(name="old-news")

        self.client.post(reverse("api-email-template-delete", args=[template.pk]))

        self.assertEqual(self._said_on(self.list_url), [])

    def test_refused_delete_says_nothing(self) -> None:
        template = EmailTemplate.objects.create(name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME + "-x")

        with patch("core.views_templated_email.locked_email_template_names", return_value={template.name}):
            response = self.client.post(
                reverse("api-email-template-delete", args=[template.pk]), data={"announce": "1"}
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._said_on(self.list_url), [])


class ElectionConfirmationTests(_ActionTestCase):
    """Only a deletion is said by the next page; the editor says its own saves."""

    def setUp(self) -> None:
        super().setUp()
        grant_permission("reviewer", ASTRA_ADD_ELECTION)
        self.enterContext(
            patch_election_groups(FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []}))
        )
        self.list_url = reverse("elections")

    def _draft(self, *, status: str = Election.Status.draft) -> Election:
        now = timezone.now()
        return Election.objects.create(
            name="Board",
            start_datetime=now + datetime.timedelta(days=10),
            end_datetime=now + datetime.timedelta(days=11),
            number_of_seats=1,
            status=status,
        )

    def _save(self, election_id: int):
        data = {"name": "Board"}
        for prefix in ("candidates", "groups"):
            data |= {f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0"}
        response = self.client.post(reverse("api-election-save-draft", args=[election_id]), data=data)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["election"]["id"]

    def test_first_save_leaves_the_saying_to_the_editor(self) -> None:
        # A server message would stay beside the editor's own after the next save.
        election_id = self._save(0)

        self.assertEqual(self._said_on(reverse("election-edit", args=[election_id])), [])

    def test_later_saves_stay_on_the_page(self) -> None:
        election = self._draft()

        self._save(election.pk)

        self.assertEqual(self._said_on(self.list_url), [])

    def test_delete(self) -> None:
        election = self._draft()

        response = self.client.post(reverse("api-election-delete-draft", args=[election.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertSaidOnce(self.list_url, "Board was deleted.")

    def test_refused_delete_says_nothing(self) -> None:
        election = self._draft(status=Election.Status.open)

        response = self.client.post(reverse("api-election-delete-draft", args=[election.pk]))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._said_on(self.list_url), [])
