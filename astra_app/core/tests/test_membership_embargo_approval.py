"""The committee sees an embargoed country wherever it can approve, and the server holds approval back."""

import datetime
import json
from typing import Any, override
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from core.models import MembershipRequest, MembershipType, Note, Organization
from core.tests.membership_committee_case import CommitteeTestCase

_WARNING = "Compliance warning: the declared country of residence, Cuba, is on the list of embargoed countries."


class EmbargoedApprovalTestCase(CommitteeTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        # A private profile must not hide the country from the committee's check.
        self.add_user("cuban", country="CU", private=True)
        self.add_user("swiss", country="CH")
        self.add_user("rep-cu", country="CU")

    def _request(self, username: str = "", *, status: str = "pending", organization: Organization | None = None) -> MembershipRequest:
        return MembershipRequest.objects.create(
            requested_username=username,
            requested_organization=organization,
            membership_type=MembershipType.objects.get(code="gold" if organization else "individual"),
            status=status,
            on_hold_at=timezone.now() - datetime.timedelta(days=1) if status == "on_hold" else None,
        )

    def _post(self, url_name: str, pk: int, **data: str) -> Any:
        return self.client.post(reverse(url_name, args=[pk]), data=data)

    def _bulk(self, scope: str, requests: list[MembershipRequest], **data: str) -> Any:
        return self.client.post(
            reverse("api-membership-requests-bulk"),
            data=json.dumps({"bulk_scope": scope, "bulk_action": "approve", "selected": [r.pk for r in requests], **data}),
            content_type="application/json",
        )

    def _status(self, membership_request: MembershipRequest) -> str:
        membership_request.refresh_from_db()
        return membership_request.status


class EmbargoedQueueTests(EmbargoedApprovalTestCase):
    def test_both_queues_name_the_country_of_the_user_or_representative(self) -> None:
        organization = Organization.objects.create(name="Acme", representative="rep-cu")
        cuban = self._request("cuban")
        swiss = self._request("swiss")
        org_request = self._request(organization=organization, status="on_hold")

        pending = self.client.get("/api/v1/membership/requests/pending", {"page": "1", "page_size": "25"}).json()
        on_hold = self.client.get("/api/v1/membership/requests/on-hold", {"page": "1", "page_size": "25"}).json()

        codes = {row["request_id"]: row["embargoed_country_code"] for row in pending["data"] + on_hold["data"]}
        self.assertEqual(codes, {cuban.pk: "CU", swiss.pk: None, org_request.pk: "CU"})
        # Reading the country must not undo the privacy redaction of the row itself.
        self.assertEqual(
            [row["target"]["full_name"] for row in pending["data"] if row["request_id"] == cuban.pk], ["cuban"]
        )

    def test_a_long_list_reads_each_account_once_in_one_batch(self) -> None:
        usernames = [f"member{number:02}" for number in range(30)]
        representatives = [f"rep{number}" for number in range(5)]
        for username in (*usernames, *representatives):
            self.add_user(username)
        for username in usernames:
            self._request(username)
        for number, representative in enumerate(representatives):
            self._request(organization=Organization.objects.create(name=f"Org {number}", representative=representative))
        # The signed-in member is read before the queue is.
        self.client.get("/api/v1/membership/requests/on-hold", {"page": "1", "page_size": "25"})
        self.fetched.clear()
        self.batches.clear()

        response = self.client.get("/api/v1/membership/requests/pending", {"page": "1", "page_size": "50"})

        self.assertEqual(response.json()["pagination"]["count"], 35)
        self.assertEqual(sorted(self.fetched), sorted([*usernames, *representatives]))
        self.assertEqual(len(self.batches), 1)


class EmbargoedApprovalRefusalTests(EmbargoedApprovalTestCase):
    def test_approve_needs_the_confirmation_and_records_it(self) -> None:
        membership_request = self._request("cuban")

        for data in ({}, {"custom_email": "1"}):
            with self.subTest(data=data):
                response = self._post("api-membership-request-approve", membership_request.pk, **data)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"], _WARNING)
                self.assertEqual(self._status(membership_request), "pending")

        response = self._post("api-membership-request-approve", membership_request.pk, embargo_confirmed="1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._status(membership_request), "approved")
        note = Note.objects.get(membership_request=membership_request, action__type="request_approved")
        self.assertEqual(note.action["embargoed_country"], "CU")

    def test_approving_an_on_hold_request_needs_the_confirmation(self) -> None:
        membership_request = self._request("cuban", status="on_hold")

        response = self._post("api-membership-request-approve-on-hold", membership_request.pk, justification="Checked")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], _WARNING)
        self.assertEqual(self._status(membership_request), "on_hold")

        response = self._post(
            "api-membership-request-approve-on-hold",
            membership_request.pk,
            justification="Checked",
            embargo_confirmed="1",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._status(membership_request), "approved")

    def test_an_organization_goes_by_its_representative(self) -> None:
        organization = Organization.objects.create(name="Acme", representative="rep-cu")
        membership_request = self._request(organization=organization)

        response = self._post("api-membership-request-approve", membership_request.pk)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], _WARNING)
        self.assertEqual(self._status(membership_request), "pending")

    def test_bulk_approval_skips_embargoed_requests_and_says_which(self) -> None:
        for scope, data in (("pending", {}), ("on_hold", {"justification": "Checked"})):
            with self.subTest(scope=scope):
                MembershipRequest.objects.all().delete()
                cuban = self._request("cuban", status=scope)
                swiss = self._request("swiss", status=scope)

                # The confirmation is for one request at a time, so bulk ignores it.
                payload = self._bulk(scope, [cuban, swiss], embargo_confirmed="1", **data).json()

                self.assertEqual(payload["approved"], 1)
                self.assertEqual(payload["failures"], 0)
                self.assertEqual(payload["skipped_embargoed"], [cuban.pk])
                self.assertEqual(payload["skipped_country_unknown"], [])
                self.assertEqual(self._status(cuban), scope)
                self.assertEqual(self._status(swiss), "approved")

    def test_bulk_approval_skips_a_request_whose_country_cannot_be_read(self) -> None:
        self.unreadable.add("swiss")
        membership_request = self._request("swiss")

        payload = self._bulk("pending", [membership_request]).json()

        self.assertEqual(payload["skipped_country_unknown"], [membership_request.pk])
        self.assertEqual(payload["approved"], 0)
        self.assertEqual(payload["failures"], 0)
        self.assertEqual(self._status(membership_request), "pending")

    def test_single_approval_is_not_held_back_when_the_country_cannot_be_read(self) -> None:
        membership_request = self._request("swiss")

        with patch("core.membership_request_workflow.embargoed_country_for_request", side_effect=RuntimeError("down")):
            response = self._post("api-membership-request-approve", membership_request.pk)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._status(membership_request), "approved")
