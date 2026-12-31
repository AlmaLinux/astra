"""Membership histories built through the real workflow, at chosen times, for the statistics API tests."""

import datetime
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, override
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from tablib import Dataset

from core.freeipa.user import FreeIPAUser
from core.membership_csv_import import MembershipCSVImportResource
from core.membership_request_workflow import (
    approve_membership_request,
    grant_direct_membership,
    ignore_membership_request,
    put_membership_request_on_hold,
    record_membership_request_created,
    reject_membership_request,
    rescind_membership_request,
    resubmit_membership_request,
)
from core.models import (
    FreeIPAPermissionGrant,
    Membership,
    MembershipLog,
    MembershipRequest,
    MembershipType,
    Organization,
)
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_VIEW_MEMBERSHIP
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
    patch_freeipa_users,
)

NOW = datetime.datetime(2026, 6, 15, 12, tzinfo=datetime.UTC)
COMMITTEE = "committee"


def utc(when: str) -> datetime.datetime:
    """*when* in UTC: YYYY-MM-DD is noon of that day, YYYY-MM-DDTHH:MM that time."""
    moment = datetime.datetime.fromisoformat(when).replace(tzinfo=datetime.UTC)
    return moment.replace(hour=12) if len(when) == len("YYYY-MM-DD") else moment


def user(
    username: str,
    *,
    country: str = "",
    groups: list[str] | None = None,
    respect_privacy: bool = True,
    **attributes: list[str],
) -> FreeIPAUser:
    data: dict[str, list[str]] = {
        "uid": [username],
        "mail": [f"{username}@example.com"],
        "memberof_group": groups or [],
        **attributes,
    }
    if country:
        data[settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR] = [country]
    return FreeIPAUser(username, data, respect_privacy=respect_privacy)


class StatisticsTestCase(TestCase):
    """Time stands at NOW, except inside :meth:`on`. Every account is in `self.directory`."""

    @override
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        ensure_core_categories()
        ensure_email_templates()
        ensure_membership_type("individual")
        ensure_membership_type("mirror")
        for code, name, dues, sort_order in (
            ("platinum", "Platinum Sponsor", 100_000, 30),
            ("gold", "Gold Sponsor", 20_000, 40),
            ("silver", "Silver Sponsor", 2_500, 50),
            ("ruby", "Ruby Sponsor", 5_000, 60),
        ):
            MembershipType.objects.update_or_create(
                code=code,
                defaults={
                    "name": name,
                    "group_cn": f"{code}-sponsors",
                    "category_id": "sponsorship",
                    "annual_dues_usd": dues,
                    "sort_order": sort_order,
                    "enabled": True,
                },
            )
        for permission in (ASTRA_VIEW_MEMBERSHIP, ASTRA_ADD_MEMBERSHIP):
            grant_permission(
                settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
                permission,
                principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            )
        self.directory = [user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])]
        self.enterContext(patch("core.freeipa.agreement.FreeIPAFASAgreement.all", return_value=[]))
        self.enterContext(patch("django.utils.timezone.now", return_value=NOW))
        login_as_freeipa(self.client, "reviewer")

    @contextmanager
    def on(self, day: str) -> Iterator[None]:
        with patch("django.utils.timezone.now", return_value=utc(day)):
            yield

    def account(self, username: str, **kwargs: Any) -> str:
        if all(existing.username != username for existing in self.directory):
            self.directory.append(user(username, **kwargs))
        return username

    @contextmanager
    def freeipa(self) -> Iterator[None]:
        with (
            patch_freeipa_users(*self.directory),
            patch("core.freeipa.user.FreeIPAUser.all", return_value=list(self.directory)),
        ):
            yield

    def get(self, route: str, **params: str) -> dict[str, Any]:
        with self.freeipa():
            response = self.client.get(reverse(route), params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def period(self, **params: str) -> dict[str, Any]:
        cache.clear()
        return self.get("api-stats-membership-period", **params)

    def renewals(self) -> dict[str, Any]:
        cache.clear()
        return self.get("api-stats-membership-renewals")

    def today(self) -> dict[str, Any]:
        cache.clear()
        return self.get("api-stats-membership-today")

    def bucket(self, payload: dict[str, Any], start: str) -> dict[str, Any]:
        return next(bucket for bucket in payload["buckets"] if bucket["start"] == start)

    def organization(self, name: str) -> Organization:
        return Organization.objects.create(name=name, representative=self.account(f"{name.lower()}-rep"))

    def submit(self, target: str | Organization, code: str, day: str) -> MembershipRequest:
        kwargs: dict[str, Any] = (
            {"requested_organization": target}
            if isinstance(target, Organization)
            else {"requested_username": self.account(target)}
        )
        with self.on(day), self.freeipa():
            request = MembershipRequest.objects.create(membership_type_id=code, **kwargs)
            record_membership_request_created(
                membership_request=request, actor_username=COMMITTEE, send_submitted_email=False
            )
        return request

    def approve(self, request: MembershipRequest, day: str) -> None:
        with self.on(day), self.freeipa():
            approve_membership_request(membership_request=request, actor_username=COMMITTEE, send_approved_email=False)

    def join(self, target: str | Organization, code: str, day: str) -> MembershipRequest:
        """Ask and be approved on *day*."""
        request = self.submit(target, code, day)
        self.approve(request, day)
        return request

    def reject(self, request: MembershipRequest, day: str) -> None:
        with self.on(day), self.freeipa():
            reject_membership_request(
                membership_request=request,
                actor_username=COMMITTEE,
                rejection_reason="No",
                send_rejected_email=False,
            )

    def ignore(self, request: MembershipRequest, day: str) -> None:
        with self.on(day), self.freeipa():
            ignore_membership_request(membership_request=request, actor_username=COMMITTEE)

    def withdraw(self, request: MembershipRequest, day: str) -> None:
        with self.on(day), self.freeipa():
            rescind_membership_request(membership_request=request, actor_username=request.requested_username)

    def hold(self, request: MembershipRequest, day: str) -> None:
        with self.on(day), self.freeipa():
            put_membership_request_on_hold(
                membership_request=request,
                actor_username=COMMITTEE,
                rfi_message="More?",
                send_rfi_email=False,
                application_url="https://example.com/request",
            )

    def answer(self, request: MembershipRequest, day: str) -> None:
        with self.on(day), self.freeipa():
            resubmit_membership_request(
                membership_request=request,
                actor_username=request.requested_username,
                updated_responses=[{"Contributions": f"More, on {day}."}],
            )

    def membership(self, target: str | Organization) -> Membership:
        if isinstance(target, Organization):
            return Membership.objects.select_related("membership_type__category").get(target_organization=target)
        return Membership.objects.select_related("membership_type__category").get(target_username=target)

    def clean_up(self, target: str | Organization, day: str) -> None:
        """The `expired` log the daily cleanup writes."""
        with self.on(day), self.freeipa():
            self.assertIsNotNone(MembershipLog.create_for_expiry(membership=self.membership(target)))

    def terminate(self, target: str | Organization, day: str) -> None:
        with self.on(day), self.freeipa():
            membership = self.membership(target)
            MembershipLog.create_for_termination(
                actor_username=COMMITTEE,
                membership_type=membership.membership_type,
                target_username=membership.target_username,
                target_organization=membership.target_organization,
            )

    def set_expiry(self, target: str | Organization, expires: str, day: str) -> None:
        with self.on(day), self.freeipa():
            membership = self.membership(target)
            MembershipLog.create_for_expiry_change(
                actor_username=COMMITTEE,
                membership_type=membership.membership_type,
                expires_at=utc(expires),
                target_username=membership.target_username,
                target_organization=membership.target_organization,
            )

    def import_members(self, rows: list[tuple[str, str]], day: str) -> None:
        """Run the membership CSV import on *day*; rows are (username, start date in the file)."""
        dataset = Dataset(headers=["Email", "Active Member", "Membership Start Date", "Membership Type"])
        for username, start in rows:
            self.account(username)
            dataset.append([f"{username}@example.com", "Active Member", start, "individual"])
        with (
            self.on(day),
            self.freeipa(),
            patch(
                "core.freeipa.user.FreeIPAUser.find_usernames_by_email",
                side_effect=lambda email: [email.partition("@")[0]],
            ),
        ):
            result = MembershipCSVImportResource(
                membership_type=MembershipType.objects.get(code="individual"),
                actor_username=COMMITTEE,
                skip_existing_active_membership=False,
            ).import_data(dataset, dry_run=False, raise_errors=True)
        self.assertEqual(result.totals["new"] + result.totals["update"], len(rows), result.totals)

    def grant(self, target: str | Organization, code: str, day: str) -> None:
        """Grant a year's membership on the Django admin's add page, on the day it starts."""
        kwargs = (
            {"target_kind": "organization", "target_organization": str(target.pk)}
            if isinstance(target, Organization)
            else {"target_kind": "user", "target_username": self.account(target)}
        )
        starts_on = utc(day).date()
        admin_client = Client()
        self.account("boss", groups=[settings.FREEIPA_ADMIN_GROUP])
        login_as_freeipa(admin_client, "boss")
        with self.on(day), self.freeipa():
            response = admin_client.post(
                reverse("admin:core_membership_add"),
                {
                    **kwargs,
                    "membership_type": code,
                    "starts_on": starts_on.isoformat(),
                    "expires_on": (starts_on + datetime.timedelta(days=365)).isoformat(),
                },
            )
        self.assertEqual(response.status_code, 302, response.content)

    def import_sponsorship(self, organization: Organization, code: str, start: str, day: str) -> None:
        """What the organization CSV import does for a row."""
        with self.on(day), self.freeipa():
            grant_direct_membership(
                actor_username=COMMITTEE,
                membership_type=MembershipType.objects.get(code=code),
                starts_at=utc(start),
                expires_at=None,
                target_organization=organization,
                approved_at=utc(day),
                import_batch_id=uuid.uuid4(),
                verify_representative=False,
            )
