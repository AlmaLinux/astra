"""A committee member over a fake FreeIPA directory, for tests of the committee's decisions.

Only the two calls that reach the server are faked, so `FreeIPAUser.get` and `get_many` keep their
caching, batching and privacy redaction.
"""

from collections.abc import Callable
from typing import override
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase

from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipType
from core.permissions import ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL, ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP
from core.tests.utils_test_data import (
    ensure_core_categories,
    ensure_email_templates,
    ensure_membership_type,
    grant_permission,
    login_as_freeipa,
)


class CommitteeTestCase(TestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()
        ensure_email_templates()
        for permission in (ASTRA_ADD_MEMBERSHIP, ASTRA_ADD_SEND_MAIL, ASTRA_CHANGE_MEMBERSHIP, ASTRA_DELETE_MEMBERSHIP):
            grant_permission(
                settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP,
                permission,
                principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            )
        ensure_membership_type("individual")
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={"name": "Gold", "group_cn": "almalinux-gold", "category_id": "sponsorship", "enabled": True},
        )

        self.directory: dict[str, dict[str, list[str]]] = {}
        # Usernames whose lookup fails, as during an outage.
        self.unreadable: set[str] = set()
        # Every account read from the server, and one entry per connection used.
        self.fetched: list[str] = []
        self.batches: list[None] = []
        self.add_user("reviewer", groups=[settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP])
        for target, replacement in (
            ("core.freeipa.user.with_freeipa_service_client_retry", self._with_client),
            ("core.freeipa.user.FreeIPAUser._fetch_full_user", self._fetch),
            ("core.freeipa.user.FreeIPAUser.add_to_group", None),
            ("core.freeipa.user.FreeIPAUser.remove_from_group", None),
            ("core.freeipa.agreement.FreeIPAFASAgreement.all", lambda: []),
        ):
            self.enterContext(patch(target) if replacement is None else patch(target, side_effect=replacement))
        login_as_freeipa(self.client, "reviewer")

    def add_user(self, username: str, *, country: str = "", private: bool = False, groups: list[str] | None = None) -> None:
        user_data = {"uid": [username], "mail": [f"{username}@example.com"], "memberof_group": groups or []}
        if country:
            user_data[settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR] = [country]
        if private:
            user_data["fasIsPrivate"] = ["TRUE"]
        self.directory[username] = user_data

    def _with_client[T](self, _get_client: object, operation: Callable[[object], T]) -> T:
        self.batches.append(None)
        return operation(object())

    def _fetch(self, _client: object, username: str) -> dict[str, list[str]] | None:
        if username in self.unreadable:
            raise RuntimeError("FreeIPA is down")
        self.fetched.append(username)
        return self.directory.get(username)

    def user(self, username: str) -> FreeIPAUser:
        return FreeIPAUser(username, self.directory[username], respect_privacy=False)
