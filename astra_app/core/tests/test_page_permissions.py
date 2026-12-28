import datetime
from typing import NamedTuple
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import Email, EmailTemplate

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.models import (
    AuditLogEntry,
    Candidate,
    Election,
    ElectionRoll,
    FreeIPAPermissionGrant,
    MailRun,
    MailRunKind,
    Membership,
    MembershipLog,
    MembershipRequest,
    Note,
    VotingCredential,
)
from core.permissions import (
    ASTRA_ADD_ELECTION,
    ASTRA_ADD_MEMBERSHIP,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE,
    ASTRA_VIEW_USER_DIRECTORY,
    MEMBERSHIP_PERMISSIONS,
)
from core.tests.utils_test_data import (
    FAR_FUTURE,
    ensure_core_categories,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_election_groups,
    patch_freeipa_groups,
    patch_freeipa_users,
    seed_row,
)

_ALL_PERMISSIONS: frozenset[str] = MEMBERSHIP_PERMISSIONS | {
    ASTRA_ADD_ELECTION,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE,
    ASTRA_VIEW_USER_DIRECTORY,
}


class StaffPagePermissionTests(TestCase):
    def test_staff_pages_answer_users_without_permission_with_404(self) -> None:
        # Same answer as the rest of the app gives users who may not see a page: a 404, never a
        # redirect to another page they may not see either.
        now = timezone.now()
        election = Election.objects.create(
            name="Draft",
            description="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=2),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        template = EmailTemplate.objects.create(name="t-perm", subject="s", content="c")
        urls = [
            reverse("send-mail"),
            reverse("email-templates"),
            reverse("email-template-create"),
            reverse("email-template-edit", args=[template.pk]),
            reverse("email-images"),
            reverse("account-invitations"),
            reverse("account-invitations-upload"),
            reverse("membership-requests"),
            reverse("membership-audit-log"),
            reverse("membership-minutes"),
            reverse("membership-stats"),
            reverse("membership-sponsors"),
            reverse("elections-turnout-report"),
            reverse("election-edit", args=[election.pk]),
        ]

        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": []})
        with patch_freeipa_users(alice):
            for url in urls:
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 404)


class _Refusal(NamedTuple):
    method: str
    url: str
    # Holding any one of these would open the endpoint; the signed-in user holds every other permission.
    missing: frozenset[str]
    data: dict[str, object] | None = None
    status: int = 403


class ApiPermissionRefusalTests(TestCase):
    """API endpoints refuse users without their permission, and nothing changes or is sent.

    Every request is one that would be carried out for a permitted user. Endpoints whose own tests
    already cover the refusal are not repeated here.
    """

    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_membership_type("individual")
        now = timezone.now()

        self.draft = Election.objects.create(
            name="Draft",
            description="",
            start_datetime=now + datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=8),
            number_of_seats=1,
            status=Election.Status.draft,
        )
        self.open = Election.objects.create(
            name="Open",
            description="",
            start_datetime=now - datetime.timedelta(days=1),
            end_datetime=now + datetime.timedelta(days=8),
            number_of_seats=1,
            status=Election.Status.open,
        )
        for election in (self.draft, self.open):
            seed_row(Candidate, election=election, freeipa_username="carol", nominated_by="bob")
        VotingCredential.objects.create(election=self.open, public_id="cred-bob", freeipa_username="bob", weight=1)
        ElectionRoll.objects.create(election=self.open, freeipa_username="bob")

        # The voter, candidate and nominator are members long enough for the draft to be startable.
        for username in ("bob", "carol"):
            membership = Membership.objects.create(
                target_username=username, membership_type_id="individual", expires_at=FAR_FUTURE
            )
            Membership.objects.filter(pk=membership.pk).update(created_at=now - datetime.timedelta(days=400))
        # One open request per row that decides one, so no row finds it already decided.
        self.requests = {
            action: MembershipRequest.objects.create(
                requested_username=f"applicant-{action}", membership_type_id="individual"
            ).pk
            for action in ("reject", "rfi", "ignore", "bulk")
        }
        self.template = EmailTemplate.objects.create(name="t-perm", subject="s", content="c")
        self.run = MailRun.objects.create(
            kind=MailRunKind.invitation_resend, scope="alice", actor="alice", finished_at=now
        )

    def _refusals(self) -> list[_Refusal]:
        election = frozenset({ASTRA_ADD_ELECTION})
        membership = frozenset({ASTRA_ADD_MEMBERSHIP})
        send_mail = frozenset({ASTRA_ADD_SEND_MAIL})
        draft, open_ = [self.draft.pk], [self.open.pk]
        requests = self.requests
        page = "?page=1&page_size=10"
        later = (self.open.end_datetime + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")

        def get(
            name: str, missing: frozenset[str], args: list[int] | None = None, *, query: str = "", status: int = 403
        ) -> _Refusal:
            return _Refusal("get", reverse(name, args=args) + query, missing, status=status)

        def post(
            name: str, missing: frozenset[str], args: list[int] | None = None, **data: object
        ) -> _Refusal:
            return _Refusal("post", reverse(name, args=args), missing, data)

        return [
            get("api-election-detail-eligible-voters", election, open_),
            get("api-election-detail-ineligible-voters", election, open_),
            # A draft is hidden rather than refused.
            get("api-election-detail-page", election, draft, status=404),
            get("api-election-detail-candidates", election, draft, status=404),
            get("api-election-start-preview", election, draft),
            post("api-election-auto-start", election, draft),
            post("api-election-start", election, draft),
            post("api-election-auto-end", election, open_),
            post("api-election-extend-end", election, open_, confirm="Open", end_datetime=later),
            post("api-election-send-mail-credentials", election, open_, username="bob"),
            get("api-election-mail-progress", election, open_),
            get("api-election-credential-email-template", election, draft),
            post("api-election-email-render-preview", election, draft, subject="s", html_content="<p>h</p>"),
            get("api-elections-turnout-report-detail", election),
            get("api-group-member-groups-search", election),
            get("api-membership-requests-pending", membership, query=page),
            get("api-membership-requests-on-hold", membership, query=page),
            post("api-membership-request-reject", membership, [requests["reject"]], reason="No."),
            post("api-membership-request-rfi", membership, [requests["rfi"]], rfi_message="Which mirror?"),
            post("api-membership-request-ignore", membership, [requests["ignore"]]),
            post("api-membership-requests-bulk", membership, bulk_action="ignore", selected=[requests["bulk"]]),
            get("api-membership-minutes", MEMBERSHIP_PERMISSIONS, query="?start=2020-01-01&end=2020-01-31"),
            get("api-stats-membership-active-memberships-chart-detail", MEMBERSHIP_PERMISSIONS),
            _Refusal("post", reverse("api-mail-progress-ack") + "?kind=invitation_resend", membership, {}),
            get("api-email-images-detail", send_mail),
            get("api-send-mail-detail", send_mail),
            get("api-email-templates-detail", send_mail | election),
            get("api-email-template-editor-new", send_mail),
            get("api-email-template-editor", send_mail, [self.template.pk]),
            post("api-email-template-render-preview", send_mail, subject="s", html_content="<p>h</p>"),
        ]

    def _state(self) -> object:
        return [
            list(model.objects.order_by("pk").values())
            for model in (Election, VotingCredential, MembershipRequest, MailRun, EmailTemplate)
        ] + [model.objects.count() for model in (AuditLogEntry, MembershipLog, Note, Email)]

    def _assert_refused(self, refusal: _Refusal, *, status: int) -> None:
        before = self._state()
        if refusal.method == "get":
            response = self.client.get(refusal.url, HTTP_ACCEPT="application/json")
        else:
            response = self.client.post(refusal.url, data=refusal.data, content_type="application/json")

        self.assertEqual(response.status_code, status)
        self.assertIn("error", response.json())
        self.assertEqual(self._state(), before)

    def test_signed_in_users_without_the_permission_are_refused(self) -> None:
        login_as_freeipa(self.client, "alice")

        committee = FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": []})
        with (
            patch_freeipa_groups(committee),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
            patch_election_groups(committee),
        ):
            for refusal in self._refusals():
                FreeIPAPermissionGrant.objects.all().delete()
                for permission in _ALL_PERMISSIONS - refusal.missing:
                    grant_permission("alice", permission)
                # New objects for each row: a user object remembers the permissions it was first asked about.
                users = [make_freeipa_user(name, email=f"{name}@example.com") for name in ("alice", "bob", "carol")]
                with self.subTest(url=refusal.url), patch_freeipa_users(*users):
                    self._assert_refused(refusal, status=refusal.status)

    def test_anonymous_requests_are_refused(self) -> None:
        for refusal in self._refusals():
            with self.subTest(url=refusal.url):
                self._assert_refused(refusal, status=403)
