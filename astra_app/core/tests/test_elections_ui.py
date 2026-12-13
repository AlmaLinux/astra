
import datetime
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote_plus

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.freeipa.user import FreeIPAUser
from core.models import Election
from core.permissions import ASTRA_ADD_ELECTION
from core.tests.utils_test_data import grant_permission, login_as_freeipa


class ElectionsSidebarLinkTests(TestCase):
    def test_sidebar_includes_elections_link(self) -> None:
        login_as_freeipa(self.client, "viewer")

        viewer = FreeIPAUser(
            "viewer",
            {
                "uid": ["viewer"],
                "memberof_group": [],
            },
        )
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer):
            resp = self.client.get(reverse("user-profile", args=["viewer"]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'href="{reverse("elections")}"')
        self.assertContains(resp, ">Elections<")


class ElectionsVoteAccessTests(TestCase):
    def test_vote_page_requires_signed_coc(self) -> None:
        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )

        coc = SimpleNamespace(signed=False)

        login_as_freeipa(self.client, "voter1")
        voter = FreeIPAUser("voter1", {"uid": ["voter1"], "memberof_group": []})
        with patch("core.freeipa.user.FreeIPAUser.get", autospec=True, return_value=voter):
            with patch("core.views_utils.get_agreement_for_user", autospec=True, return_value=coc):
                resp = self.client.get(reverse("election-vote", args=[election.id]), follow=False)

        self.assertEqual(resp.status_code, 302)
        expected = (
            f"{reverse('settings')}?tab=agreements&agreement={quote_plus(settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN)}"
        )
        location = str(resp["Location"])
        self.assertTrue(location.startswith(expected))
        self.assertIn("return=", location)


class ElectionsListShellTests(TestCase):
    def test_elections_list_returns_vue_shell_without_querying_rows(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        Election.objects.create(
            name="Rendered server election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.views_elections.detail._visible_elections_queryset", return_value=[]) as visible_elections,
        ):
            resp = self.client.get(reverse("elections"))

        self.assertEqual(resp.status_code, 200)
        visible_elections.assert_not_called()
        self.assertContains(resp, 'data-elections-root')
        self.assertContains(resp, reverse("api-elections"))
        self.assertNotContains(resp, "Rendered server election")


class ElectionsVoteShellTests(TestCase):
    def test_election_vote_returns_vue_shell_without_server_side_ballot_data(self) -> None:
        login_as_freeipa(self.client, "voter")

        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=1,
            status=Election.Status.open,
        )
        voter = FreeIPAUser("voter", {"uid": ["voter"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=voter),
            patch("core.views_elections.vote.block_action_without_coc", return_value=None),
        ):
            resp = self.client.get(reverse("election-vote", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-election-vote-root')
        self.assertContains(resp, reverse("api-election-vote", args=[election.id]))
        self.assertContains(
            resp,
            f'data-election-vote-submit-api-url="{reverse("api-election-vote-submit", args=[election.id])}"',
        )
        self.assertContains(resp, f'data-election-vote-verify-url="{reverse("ballot-verify")}"')
        self.assertNotContains(resp, "Voting window")
        self.assertNotContains(resp, "Candidates")


class ElectionsDetailShellTests(TestCase):
    def test_election_detail_returns_vue_shell_without_server_side_page_data(self) -> None:
        login_as_freeipa(self.client, "viewer")

        now = timezone.now()
        election = Election.objects.create(
            name="Board election",
            description="Elect the board",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=1),
            number_of_seats=2,
            status=Election.Status.open,
            url="https://example.com/elections/board-2026",
        )

        viewer = FreeIPAUser("viewer", {"uid": ["viewer"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=viewer),
            patch("core.views_elections.detail._load_candidate_users") as load_candidate_users,
            patch("core.views_elections.detail._election_detail_summary_context") as summary_context,
            patch("core.views_elections.detail._vote_access") as vote_access,
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        load_candidate_users.assert_not_called()
        summary_context.assert_not_called()
        vote_access.assert_not_called()
        self.assertContains(resp, 'data-election-detail-root')
        self.assertContains(resp, '<div class="col-lg-8">\n      <div\n        data-election-detail-root')
        self.assertContains(resp, '<div class="row" data-election-detail-wide-sections></div>')
        content = resp.content.decode()
        self.assertLess(content.index('data-election-detail-root'), content.index('<div class="col-lg-4">'))
        self.assertLess(content.index('<div class="col-lg-4">'), content.index('data-election-detail-wide-sections'))
        self.assertContains(resp, reverse("api-election-detail-page", args=[election.id]))
        self.assertContains(resp, reverse("api-election-detail-candidates", args=[election.id]))
        self.assertNotContains(resp, "candidate-card-divider")
        self.assertNotContains(resp, "Elect the board")
        self.assertNotContains(resp, "https://example.com/elections/board-2026")

    def test_manager_shell_does_not_depend_on_the_election_status(self) -> None:
        """Start/conclude/tally update the page in place, so nothing in the shell may follow the status."""
        login_as_freeipa(self.client, "admin")
        grant_permission("admin", ASTRA_ADD_ELECTION)
        now = timezone.now()
        election = Election.objects.create(
            name="Draft election",
            description="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        admin = FreeIPAUser("admin", {"uid": ["admin"], "memberof_group": []})

        with (
            patch("core.freeipa.user.FreeIPAUser.get", return_value=admin),
            patch("core.views_elections.detail.elections_services.interrupted_start") as interrupted_start,
        ):
            resp = self.client.get(reverse("election-detail", args=[election.id]))

        self.assertEqual(resp.status_code, 200)
        interrupted_start.assert_not_called()
        # Every section the election can reach once started is already wired up on the draft's page.
        self.assertContains(resp, reverse("api-election-send-mail-credentials", args=[election.id]))
        self.assertContains(resp, reverse("api-election-complete-start", args=[election.id]))
        self.assertContains(resp, "core/vendor/codemirror/codemirror.min.js")
        self.assertContains(resp, "core/js/templated_email.js")
        self.assertNotContains(resp, "data-election-status")
        self.assertNotContains(resp, "data-election-interrupted-start-root")
