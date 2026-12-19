"""Shared plumbing for the E2E `*_reset` management commands that the Playwright suites call."""

import json
from collections.abc import Iterable
from typing import override

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.freeipa.e2e_registry import get_e2e_service_client, is_e2e_fake_freeipa_enabled, seed_e2e_user
from core.models import FreeIPAPermissionGrant


class E2EResetCommand(BaseCommand):
    """Reset one E2E scenario in a single transaction and print its JSON payload for the spec to read.

    Refuses to run outside the fake-FreeIPA E2E stack, since every reset rewrites directory state.
    """

    def reset(self) -> dict[str, object]:
        raise NotImplementedError

    @override
    def handle(self, *args: object, **options: object) -> None:
        if not is_e2e_fake_freeipa_enabled():
            name = type(self).__module__.rpartition(".")[2]
            raise CommandError(f"{name} requires ASTRA_E2E_MODE=True and ASTRA_E2E_FAKE_FREEIPA_ENABLED=True.")

        with transaction.atomic():
            payload = self.reset()
        self.stdout.write(json.dumps(payload))


def ensure_committee_grants(*permissions: str, members: Iterable[str] = ()) -> None:
    """Create the membership committee group in the fake directory, make `members` committee
    members (and packagers), and grant the committee group `permissions`."""
    committee_group = settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP
    # The startup sync refuses to boot unless the committee groups are FAS groups.
    get_e2e_service_client().group_add(
        committee_group, o_description="Fake E2E membership committee group", fasgroup=True
    )
    for username in members:
        seed_e2e_user(username, memberof_group=["packagers", committee_group])
    for permission in permissions:
        FreeIPAPermissionGrant.objects.get_or_create(
            permission=permission,
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            principal_name=committee_group,
        )


def ensure_user_grants(username: str, *permissions: str) -> None:
    """Grant `permissions` directly to one E2E user."""
    for permission in permissions:
        FreeIPAPermissionGrant.objects.get_or_create(
            permission=permission,
            principal_type=FreeIPAPermissionGrant.PrincipalType.user,
            principal_name=username,
        )
