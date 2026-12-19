import datetime
import re
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from unittest.mock import MagicMock, patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from post_office.models import EmailTemplate

from core.freeipa.auth_backend import (
    SESSION_CREDENTIAL_FINGERPRINT_KEY,
    SESSION_USERNAME_KEY,
    credential_fingerprint,
)
from core.freeipa.user import FreeIPAUser
from core.models import FreeIPAPermissionGrant, MembershipTypeCategory
from core.templated_email import bulk_save_emails, configured_email_template_names

# Expiry for fixtures that only need an active membership that never nears renewal.
FAR_FUTURE = datetime.datetime(2099, 1, 1, tzinfo=datetime.UTC)

_CAMEL_CASE_KEY = re.compile(r"[a-z0-9][A-Z]")


def login_as_freeipa(client: Client, username: str, *, fingerprint: str = "") -> None:
    """Log the test client in as a FreeIPA user, the way the FreeIPA auth backend leaves the session.

    The default fingerprint matches a user without krbLastPwdChange, which is what fake test users have.
    """
    session = client.session
    session[SESSION_USERNAME_KEY] = username
    session[SESSION_CREDENTIAL_FINGERPRINT_KEY] = fingerprint
    session.save()


def login_as_live_freeipa(client: Client, username: str) -> None:
    """Log in as an account that exists on the dev FreeIPA VM, for tests that don't patch `FreeIPAUser.get`.

    The session must carry the real record's password date to survive the fingerprint check.
    """
    login_as_freeipa(client, username, fingerprint=credential_fingerprint(FreeIPAUser.get(username)))


def patch_freeipa_users(*users: FreeIPAUser) -> AbstractContextManager[MagicMock]:
    """Patch `FreeIPAUser.get` to return these users by username, and None for anyone else."""
    by_username = {user.username: user for user in users}
    return patch(
        "core.freeipa.user.FreeIPAUser.get",
        side_effect=lambda username, **_kwargs: by_username.get(username),
    )


def grant_permission(
    principal_name: str,
    permission: str,
    *,
    principal_type: FreeIPAPermissionGrant.PrincipalType = FreeIPAPermissionGrant.PrincipalType.user,
) -> FreeIPAPermissionGrant:
    """Grant an Astra permission to a FreeIPA user (default) or group.

    Idempotent, so setUp and a test may both grant the same permission.
    """
    grant, _created = FreeIPAPermissionGrant.objects.get_or_create(
        principal_type=principal_type,
        principal_name=principal_name,
        permission=permission,
    )
    return grant


def camel_case_key_paths(payload: object, path: str = "$") -> list[str]:
    """The path of every camelCase key in a JSON payload; /api/v1 keys are snake_case."""
    if isinstance(payload, dict):
        found: list[str] = []
        for key, value in payload.items():
            key_path = f"{path}.{key}"
            if _CAMEL_CASE_KEY.search(str(key)):
                found.append(key_path)
            found.extend(camel_case_key_paths(value, key_path))
        return found
    if isinstance(payload, list):
        return [found for item in payload for found in camel_case_key_paths(item, f"{path}[]")]
    return []


def migrate_to_latest() -> None:
    """Restore the full schema after a test pinned the database to an older migration.

    Register with `addCleanup` in migration tests: the test database is shared, so
    leaving it mid-history breaks later tests that use newer columns.
    """
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())


@contextmanager
def capture_sent_emails() -> Iterator[MagicMock]:
    """Record single sends (one bulk_save_emails call per email) without delivering them.

    Emails are still saved, since callers use their ids (e.g. for notes).
    """
    with (
        patch("post_office.models.Email.dispatch"),
        patch("core.templated_email.bulk_save_emails", wraps=bulk_save_emails) as save_mock,
    ):
        yield save_mock


def ensure_core_categories() -> None:
    """Ensure core membership categories exist for tests that create membership types."""
    category_specs = [
        ("individual", True, False),
        ("mirror", True, True),
        ("sponsorship", False, True),
        ("contributor", True, False),
        ("emeritus", True, False),
    ]

    for sort_order, (name, is_individual, is_organization) in enumerate(category_specs):
        MembershipTypeCategory.objects.update_or_create(
            name=name,
            defaults={
                "is_individual": is_individual,
                "is_organization": is_organization,
                "sort_order": sort_order,
            },
        )


def ensure_email_templates() -> None:
    """Ensure configured runtime email templates exist in the test database.

    Keep tests aligned with runtime SSOT (`configured_email_template_names`) so
    setting changes do not silently drift from test fixtures.
    """
    for name in sorted(configured_email_template_names()):
        EmailTemplate.objects.get_or_create(
            name=name,
            defaults={
                "subject": f"[{name}] Subject",
                "content": f"[{name}] Body",
                "html_content": f"<p>[{name}] Body</p>",
            },
        )
