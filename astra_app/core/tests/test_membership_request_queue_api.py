import datetime
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from post_office.models import STATUS, Email, Log

from core.freeipa.user import FreeIPAUser
from core.models import (
    FreeIPAPermissionGrant,
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    Note,
    Organization,
)
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    make_freeipa_user,
    patch_freeipa_users,
)


class MembershipRequestQueueApiTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )
        ensure_membership_type("individual")

    def _page_query(self, *, length: int) -> dict[str, str]:
        return {"page": "1", "page_size": str(length)}

    def test_pending_endpoint_returns_data_only_page_envelope(self) -> None:
        membership_type = MembershipType.objects.get(code="individual")
        pending_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
            responses=[{"Contributions": "<b>Docs</b>"}],
        )
        MembershipLog.objects.create(
            actor_username="charlie",
            target_username="alice",
            membership_type=membership_type,
            membership_request=pending_request,
            action=MembershipLog.Action.requested,
        )

        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        alice = FreeIPAUser("alice", {"uid": ["alice"], "displayname": ["Alice User"], "memberof_group": []})
        charlie = make_freeipa_user("charlie", email="charlie@example.com")

        login_as_freeipa(self.client, "reviewer")

        with (
            patch_freeipa_users(reviewer),
            patch(
                "core.freeipa.user.FreeIPAUser.get_many",
                return_value={user.username: user for user in [reviewer, alice, charlie] if user.username},
            ),
        ):
            response = self.client.get(
                "/api/v1/membership/requests/pending",
                data={
                    **self._page_query(length=25),
                    "queue_filter": "all",
                },
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()

        self.assertEqual(payload["pagination"], {"count": 1, "page": 1, "num_pages": 1, "page_size": 25})
        self.assertEqual(
            payload["pending_filter"],
            {
                "selected": "all",
                "options": [
                    {"value": "all", "count": 1},
                    {"value": "renewals", "count": 0},
                    {"value": "sponsorships", "count": 0},
                    {"value": "individuals", "count": 1},
                    {"value": "mirrors", "count": 0},
                ],
            },
        )
        self.assertEqual(len(payload["data"]), 1)
        row = payload["data"][0]

        self.assertEqual(row["request_id"], pending_request.pk)
        self.assertEqual(row["requested_at"], pending_request.requested_at.isoformat())
        self.assertEqual(row["requested_by"]["username"], "charlie")
        self.assertEqual(
            row["target"],
            {"kind": "user", "username": "alice", "full_name": "Alice User", "deleted": False},
        )
        # Answers are raw text the UI escapes, not server-rendered HTML.
        self.assertEqual(
            row["responses"],
            [
                {
                    "question": "Contributions",
                    "answer_text": "<b>Docs</b>",
                    "segments": [{"kind": "text", "text": "<b>Docs</b>"}],
                }
            ],
        )
        self.assertNotIn("detail_url", row)
        self.assertNotIn("action_urls", row)
        self.assertNotIn("capabilities", row)
        self.assertNotIn("url", row["target"])
        self.assertNotIn("url", row["requested_by"])
        self.assertNotIn("compact_notes", row)
        self.assertNotIn("note_summary", row)
        self.assertNotIn("note_details", row)

    def test_pending_endpoint_normalizes_responses_like_the_detail_page(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
            responses=[{"Contributions": "Docs"}, {"Additional info": "Legacy label"}, {"Blank": "  "}],
        )
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        alice = make_freeipa_user("alice")

        login_as_freeipa(self.client, "reviewer")
        with (
            patch_freeipa_users(reviewer),
            patch(
                "core.freeipa.user.FreeIPAUser.get_many",
                return_value={"reviewer": reviewer, "alice": alice},
            ),
        ):
            response = self.client.get(
                "/api/v1/membership/requests/pending",
                data=self._page_query(length=25),
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(item["question"], item["answer_text"]) for item in response.json()["data"][0]["responses"]],
            [("Contributions", "Docs"), ("Additional information", "Legacy label")],
        )

    def test_membership_request_note_summary_api_does_not_use_preload_or_detail_paths(self) -> None:
        pending_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        Note.objects.create(
            membership_request=pending_request,
            username="reviewer",
            action={"type": "vote", "value": "disapprove"},
        )
        Note.objects.create(
            membership_request=pending_request,
            username="reviewer",
            content="Need one more check.",
        )
        Note.objects.create(
            membership_request=pending_request,
            username="reviewer",
            action={"type": "vote", "value": "approve"},
        )
        Note.objects.create(
            membership_request=pending_request,
            username="second-reviewer",
            action={"type": "vote", "value": "disapprove"},
        )

        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

        login_as_freeipa(self.client, "reviewer")

        with (
            patch_freeipa_users(reviewer),
            patch(
                "core.views_membership.committee.build_note_details",
                side_effect=AssertionError("request notes summary must not use detail builders"),
            ),
        ):
            response = self.client.get(
                reverse("api-membership-request-notes-summary", args=[pending_request.pk]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "note_count": 4,
                "approvals": 1,
                "disapprovals": 1,
                "current_user_vote": "approve",
            },
        )

    def test_membership_request_note_read_endpoints_return_json_for_anonymous_access(self) -> None:
        pending_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        for url in (
            reverse("api-membership-request-notes-summary", args=[pending_request.pk]),
            reverse("api-membership-request-notes", args=[pending_request.pk]),
        ):
            with self.subTest(url=url):
                response = self.client.get(url, HTTP_ACCEPT="application/json")

                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.headers["Content-Type"], "application/json")
                self.assertEqual(response.json(), {"ok": False, "error": "Authentication required."})

    def test_membership_request_note_read_endpoints_return_json_for_unauthorized_access(self) -> None:
        pending_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[],
        )

        login_as_freeipa(self.client, "reviewer")

        for url in (
            reverse("api-membership-request-notes-summary", args=[pending_request.pk]),
            reverse("api-membership-request-notes", args=[pending_request.pk]),
        ):
            with self.subTest(url=url):
                with patch_freeipa_users(reviewer):
                    response = self.client.get(url, HTTP_ACCEPT="application/json")

                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.headers["Content-Type"], "application/json")
                self.assertEqual(response.json(), {"ok": False, "error": "Permission denied."})

    def test_membership_request_note_read_endpoints_return_json_for_missing_request(self) -> None:
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

        login_as_freeipa(self.client, "reviewer")

        for url in (
            reverse("api-membership-request-notes-summary", args=[999999]),
            reverse("api-membership-request-notes", args=[999999]),
        ):
            with self.subTest(url=url):
                with patch_freeipa_users(reviewer):
                    response = self.client.get(url, HTTP_ACCEPT="application/json")

                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.headers["Content-Type"], "application/json")
                self.assertEqual(response.json(), {"ok": False, "error": "Membership request not found."})

    def test_membership_request_note_detail_api_omits_aggregate_only_request_link_metadata(self) -> None:
        pending_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        Note.objects.create(
            membership_request=pending_request,
            username="reviewer",
            content="Request detail note",
        )

        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer):
            response = self.client.get(
                reverse("api-membership-request-notes", args=[pending_request.pk]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload["groups"]), 1)
        self.assertNotIn("membership_request_id", payload["groups"][0])
        self.assertNotIn("membership_request_url", payload["groups"][0])

    def test_on_hold_endpoint_returns_page_envelope(self) -> None:
        on_hold_request = MembershipRequest.objects.create(
            requested_username="bob",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now() - datetime.timedelta(days=3),
        )

        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        bob = make_freeipa_user("bob", email="bob@example.com")

        login_as_freeipa(self.client, "reviewer")

        with (
            patch_freeipa_users(reviewer),
            patch(
                "core.freeipa.user.FreeIPAUser.get_many",
                return_value={user.username: user for user in [reviewer, bob] if user.username},
            ),
        ):
            response = self.client.get(
                "/api/v1/membership/requests/on-hold",
                data=self._page_query(length=10),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()

        self.assertEqual(payload["pagination"], {"count": 1, "page": 1, "num_pages": 1, "page_size": 10})
        self.assertEqual(len(payload["data"]), 1)
        row = payload["data"][0]

        self.assertEqual(row["request_id"], on_hold_request.pk)
        self.assertEqual(row["status"], MembershipRequest.Status.on_hold)
        self.assertEqual(row["on_hold_since"], on_hold_request.on_hold_at.isoformat())
        self.assertNotIn("detail_url", row)
        self.assertNotIn("action_urls", row)
        self.assertNotIn("capabilities", row)
        self.assertNotIn("compact_notes", row)

    def test_membership_request_note_details_endpoint_returns_grouped_content_only(self) -> None:
        pending_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        note_timestamp = timezone.make_aware(datetime.datetime(2026, 4, 21, 12, 34, 56))
        log_timestamp = timezone.make_aware(datetime.datetime(2026, 4, 21, 13, 45, 56))
        email = Email.objects.create(
            from_email="noreply@example.com",
            to="alice@example.com",
            subject="Approval notice",
            message="Plain text body",
            html_message="<p>HTML body</p>",
            headers={"Reply-To": "committee@example.com"},
        )
        log = Log.objects.create(
            email=email,
            status=STATUS.sent,
            message="sent",
            exception_type="",
        )
        Log.objects.filter(pk=log.pk).update(date=log_timestamp)
        note = Note.objects.create(
            membership_request=pending_request,
            username="reviewer",
            action={"type": "contacted", "kind": "approved", "email_id": email.id},
        )
        Note.objects.filter(pk=note.pk).update(timestamp=note_timestamp)

        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        alice = make_freeipa_user("alice", email="alice@example.com")

        login_as_freeipa(self.client, "reviewer")

        with (
            patch_freeipa_users(reviewer),
            patch(
                "core.freeipa.user.FreeIPAUser.get_many",
                return_value={user.username: user for user in [reviewer, alice] if user.username},
            ),
        ):
            response = self.client.get(
                f"/api/v1/membership/notes/{pending_request.pk}",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("groups", payload)
        self.assertNotIn("note_count", payload)
        self.assertNotIn("approvals", payload)
        self.assertNotIn("disapprovals", payload)
        self.assertNotIn("current_user_vote", payload)
        self.assertEqual(payload["groups"][0]["timestamp"], note_timestamp.isoformat())
        contacted_email = payload["groups"][0]["entries"][0]["contacted_email"]

        self.assertEqual(contacted_email["email_id"], email.id)
        self.assertEqual(contacted_email["subject"], "Approval notice")
        self.assertEqual(contacted_email["to"], ["alice@example.com"])
        self.assertEqual(contacted_email["from_email"], "noreply@example.com")
        self.assertEqual(contacted_email["reply_to"], "committee@example.com")
        self.assertEqual(contacted_email["html"], "<p>HTML body</p>")
        self.assertEqual(contacted_email["text"], "Plain text body")
        self.assertEqual(contacted_email["logs"][0]["date"], log_timestamp.isoformat())

    def test_note_whose_email_was_deleted_by_mail_retention_still_renders(self) -> None:
        pending_request = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        email = Email.objects.create(from_email="noreply@example.com", to="alice@example.com", subject="Approval")
        Note.objects.create(
            membership_request=pending_request,
            username="reviewer",
            action={"type": "contacted", "kind": "approved", "email_id": email.id},
        )
        email_id = email.id
        email.delete()

        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        alice = make_freeipa_user("alice", email="alice@example.com")
        login_as_freeipa(self.client, "reviewer")

        with (
            patch_freeipa_users(reviewer),
            patch(
                "core.freeipa.user.FreeIPAUser.get_many",
                return_value={user.username: user for user in [reviewer, alice] if user.username},
            ),
        ):
            response = self.client.get(
                f"/api/v1/membership/notes/{pending_request.pk}",
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        entry = response.json()["groups"][0]["entries"][0]
        self.assertEqual(entry["action"]["email_id"], email_id)
        self.assertNotIn("contacted_email", entry)

    def test_pending_endpoint_rejects_undocumented_query_parameter(self) -> None:
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer):
            response = self.client.get(
                "/api/v1/membership/requests/pending",
                data={
                    **self._page_query(length=25),
                    "queue_filter": "all",
                    "unexpected": "1",
                },
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "Invalid query parameters.")

    def test_pending_endpoint_rejects_non_positive_or_too_large_length(self) -> None:
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        login_as_freeipa(self.client, "reviewer")

        invalid_lengths = (0, 101)
        with patch_freeipa_users(reviewer):
            for length in invalid_lengths:
                with self.subTest(length=length):
                    response = self.client.get(
                        "/api/v1/membership/requests/pending",
                        data={
                            **self._page_query(length=length),
                            "queue_filter": "all",
                        },
                        HTTP_ACCEPT="application/json",
                    )

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"], "Invalid query parameters.")

    def test_each_pending_filter_serves_the_requests_it_counts(self) -> None:
        ensure_membership_type("mirror")
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )
        organization = Organization.objects.create(name="Acme", representative="rep")
        # alice and Acme already hold what they ask for, so theirs are renewals.
        for target in ({"target_username": "alice", "membership_type_id": "individual"},
                       {"target_organization": organization, "membership_type_id": "gold"}):
            Membership.objects.create(expires_at=timezone.now() + datetime.timedelta(days=30), **target)
        requests = {
            "alice": MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual"),
            "acme": MembershipRequest.objects.create(requested_organization=organization, membership_type_id="gold"),
            "bob": MembershipRequest.objects.create(requested_username="bob", membership_type_id="mirror"),
            "carol": MembershipRequest.objects.create(requested_username="carol", membership_type_id="individual"),
        }
        # Whoever filed carol's request no longer has an account.
        MembershipLog.objects.create(
            actor_username="gone",
            target_username="carol",
            membership_type_id="individual",
            membership_request=requests["carol"],
            action=MembershipLog.Action.requested,
        )
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        users = [reviewer, *(make_freeipa_user(name) for name in ("alice", "bob", "carol", "rep"))]
        login_as_freeipa(self.client, "reviewer")

        expected = {
            "all": {"alice", "acme", "bob", "carol"},
            "renewals": {"alice", "acme"},
            "individuals": {"alice", "carol"},
            "mirrors": {"bob"},
            "sponsorships": {"acme"},
        }
        with patch_freeipa_users(*users):
            for queue_filter, names in expected.items():
                with self.subTest(queue_filter=queue_filter):
                    payload = self.client.get(
                        reverse("api-membership-requests-pending"),
                        data={**self._page_query(length=25), "queue_filter": queue_filter},
                    ).json()

                    rows = {row["request_id"]: row for row in payload["data"]}
                    self.assertEqual(set(rows), {requests[name].pk for name in names})
                    self.assertEqual(
                        {option["value"]: option["count"] for option in payload["pending_filter"]["options"]},
                        {value: len(members) for value, members in expected.items()},
                    )
                    if queue_filter == "all":
                        self.assertIs(rows[requests["carol"].pk]["requested_by"]["deleted"], True)

    def test_queues_reject_an_unknown_filter_or_a_bad_page(self) -> None:
        reviewer = make_freeipa_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer):
            for route, params in (
                ("api-membership-requests-pending", {**self._page_query(length=25), "queue_filter": "everything"}),
                ("api-membership-requests-on-hold", {"page": "0", "page_size": "25"}),
            ):
                with self.subTest(route=route):
                    response = self.client.get(reverse(route), data=params)

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"], "Invalid query parameters.")

    def test_pending_endpoint_accepts_length_up_to_100(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )

        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        alice = make_freeipa_user("alice", email="alice@example.com")

        login_as_freeipa(self.client, "reviewer")

        with (
            patch_freeipa_users(reviewer),
            patch(
                "core.freeipa.user.FreeIPAUser.get_many",
                return_value={user.username: user for user in [reviewer, alice] if user.username},
            ),
        ):
            response = self.client.get(
                "/api/v1/membership/requests/pending",
                data={
                    **self._page_query(length=100),
                    "queue_filter": "all",
                },
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["pagination"]["count"], 1)

    def test_pending_endpoint_serves_the_requested_page_and_clamps_past_the_end(self) -> None:
        usernames = ("alice", "bob", "carol")
        for username in usernames:
            MembershipRequest.objects.create(
                requested_username=username,
                membership_type_id="individual",
                status=MembershipRequest.Status.pending,
            )
        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )
        users = {name: make_freeipa_user(name, email=f"{name}@example.com") for name in usernames}
        login_as_freeipa(self.client, "reviewer")

        for page, expected_page, expected_rows in (("2", 2, 1), ("9", 2, 1)):
            with self.subTest(page=page), patch_freeipa_users(reviewer), patch(
                "core.freeipa.user.FreeIPAUser.get_many", return_value=users
            ):
                response = self.client.get(
                    "/api/v1/membership/requests/pending",
                    data={"page": page, "page_size": "2", "queue_filter": "all"},
                    HTTP_ACCEPT="application/json",
                )

            self.assertEqual(response.status_code, 200)
            payload = response.json()
            self.assertEqual(payload["pagination"], {"count": 3, "page": expected_page, "num_pages": 2, "page_size": 2})
            self.assertEqual(len(payload["data"]), expected_rows)

    def test_membership_requests_page_renders_vue_shell(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.pending,
        )
        MembershipRequest.objects.create(
            requested_username="bob",
            membership_type_id="individual",
            status=MembershipRequest.Status.on_hold,
            on_hold_at=timezone.now() - datetime.timedelta(days=1),
        )

        reviewer = make_freeipa_user(
            "reviewer",
            email="reviewer@example.com",
            groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
        )

        login_as_freeipa(self.client, "reviewer")

        with patch_freeipa_users(reviewer):
            response = self.client.get(
                f"{reverse('membership-requests')}?filter=renewals&pending_page=2&on_hold_page=3"
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-membership-requests-root')
        self.assertContains(response, '/api/v1/membership/requests/pending')
        self.assertContains(response, '/api/v1/membership/requests/on-hold')
        self.assertContains(response, 'src/entrypoints/membershipRequests.ts')
        self.assertContains(response, 'data-membership-request-approve-template=')
        self.assertContains(response, 'data-membership-request-approve-on-hold-template=')
        self.assertContains(response, 'data-membership-request-reject-template=')
        self.assertContains(response, 'data-membership-request-rfi-template=')
        self.assertContains(response, 'data-membership-request-ignore-template=')
        self.assertContains(response, f'data-membership-requests-send-mail-url="{reverse("send-mail")}"')
        self.assertContains(response, 'data-membership-request-note-add-template=')
        self.assertContains(response, 'data-membership-request-note-summary-template=')
        self.assertContains(response, 'data-membership-request-note-detail-template=')
        self.assertNotContains(response, 'Request #1')


