from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.membership_notes import CUSTOS
from core.models import FreeIPAPermissionGrant, MembershipRequest, Note
from core.permissions import ASTRA_ADD_MEMBERSHIP
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
)


class MembershipNotesApiEndpointTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

        grant_permission(
            settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
            ASTRA_ADD_MEMBERSHIP,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
        )

        ensure_membership_type("individual")

    def _reviewer(self) -> FreeIPAUser:
        return FreeIPAUser(
            "reviewer",
            {
                "uid": ["reviewer"],
                "mail": ["reviewer@example.com"],
                "memberof_group": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP],
            },
        )

    def test_request_notes_add_api_rejects_blank_message_note(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            response = self.client.post(
                reverse("api-membership-request-notes-add", args=[req.pk]),
                data={"note_action": "message", "message": "   \n\t"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Note text is required."})
        self.assertFalse(Note.objects.filter(membership_request=req).exists())

    def test_aggregate_add_api_persists_to_latest_pending_then_returns_json(self) -> None:
        ensure_membership_type("mirror", sort_order=1)
        old_request = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        latest_pending = MembershipRequest.objects.create(requested_username="alice", membership_type_id="mirror")
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            response = self.client.post(
                reverse("api-membership-notes-aggregate-add"),
                data={
                    "target_type": "user",
                    "target": "alice",
                    "note_action": "message",
                    "message": "aggregate note",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        self.assertFalse(
            Note.objects.filter(
                membership_request=old_request,
                username="reviewer",
                content="aggregate note",
            ).exists()
        )
        self.assertTrue(
            Note.objects.filter(
                membership_request=latest_pending,
                username="reviewer",
                content="aggregate note",
            ).exists()
        )

    def test_aggregate_add_api_falls_back_to_the_latest_closed_request(self) -> None:
        MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.rejected,
        )
        latest = MembershipRequest.objects.create(
            requested_username="alice",
            membership_type_id="individual",
            status=MembershipRequest.Status.approved,
        )
        login_as_freeipa(self.client, "reviewer")

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            response = self.client.post(
                reverse("api-membership-notes-aggregate-add"),
                data={"target_type": "user", "target": "alice", "message": "after the decision"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Note.objects.get().membership_request, latest)

    def test_request_notes_detail_api_marks_custos_groups(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        Note.objects.create(
            membership_request=req,
            username=CUSTOS,
            content="system note",
            action={},
        )

        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            response = self.client.get(
                reverse("api-membership-request-notes", args=[req.pk]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        custos_group = payload["groups"][0]
        self.assertIs(custos_group["is_custos"], True)
        self.assertEqual(payload["avatar_urls"], {})

    def test_request_notes_detail_api_includes_representative_change_usernames(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        # An empty old representative means the organization was just claimed.
        for old in ("carol", ""):
            Note.objects.create(
                membership_request=req,
                username="reviewer",
                content=None,
                action={"type": "representative_changed", "old": old, "new": "bob"},
            )
        Note.objects.create(membership_request=req, username="reviewer", content=None, action={"type": "request_approved"})

        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            response = self.client.get(
                reverse("api-membership-request-notes", args=[req.pk]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        entries = [entry for group in response.json()["groups"] for entry in group["entries"]]
        self.assertEqual(
            [entry["action"] for entry in entries],
            [
                {"type": "representative_changed", "old": "carol", "new": "bob"},
                {"type": "representative_changed", "old": "", "new": "bob"},
                {"type": "request_approved"},
            ],
        )

    def test_request_notes_summary_api_uses_latest_vote_for_current_user(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        Note.objects.create(membership_request=req, username="reviewer", action={"type": "vote", "value": "approve"})
        Note.objects.create(membership_request=req, username="reviewer", action={"type": "vote", "value": "disapprove"})
        Note.objects.create(membership_request=req, username="other", action={"type": "vote", "value": "approve"})

        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            response = self.client.get(
                reverse("api-membership-request-notes-summary", args=[req.pk]),
                HTTP_ACCEPT="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "note_count": 3,
                "approvals": 1,
                "disapprovals": 1,
                "current_user_vote": "disapprove",
            },
        )

    def test_aggregate_add_api_rejects_invalid_org_target(self) -> None:
        login_as_freeipa(self.client, "reviewer")
        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            response = self.client.post(
                reverse("api-membership-notes-aggregate-add"),
                data={
                    "target_type": "org",
                    "target": "not-an-int",
                    "note_action": "message",
                    "message": "invalid org",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "Invalid target."})

    def test_notes_that_name_no_request_or_cannot_be_saved_are_refused(self) -> None:
        req = MembershipRequest.objects.create(requested_username="alice", membership_type_id="individual")
        login_as_freeipa(self.client, "reviewer")
        aggregate = reverse("api-membership-notes-aggregate-add")
        own = reverse("api-membership-request-notes-add", args=[req.pk])
        cases = (
            (aggregate, {"message": "x"}, 400, "Missing target."),
            (aggregate, {"target_type": "team", "target": "alice", "message": "x"}, 400, "Invalid target type."),
            (
                aggregate,
                {"target_type": "user", "target": "nobody", "message": "x"},
                404,
                "No matching membership request.",
            ),
            (
                reverse("api-membership-request-notes-add", args=[req.pk + 1000]),
                {"message": "x"},
                404,
                "Membership request not found.",
            ),
            (own, {"note_action": "approve", "message": "x"}, 400, "Invalid note action."),
            # A vote belongs to one request, so the aggregate timeline does not take one.
            (
                aggregate,
                {"target_type": "user", "target": "alice", "note_action": "vote_approve"},
                400,
                "Invalid note action.",
            ),
        )

        with patch("core.freeipa.user.FreeIPAUser.get", return_value=self._reviewer()):
            for url, data, status, error in cases:
                with self.subTest(data=data):
                    response = self.client.post(url, data=data)
                    self.assertEqual((response.status_code, response.json()["error"]), (status, error))

            with patch("core.views_membership.committee.add_note", side_effect=RuntimeError("database gone")):
                response = self.client.post(own, data={"message": "x"})

        self.assertEqual((response.status_code, response.json()["error"]), (500, "Failed to add note."))
        self.assertFalse(Note.objects.exists())
