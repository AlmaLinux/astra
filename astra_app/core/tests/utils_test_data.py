import base64
import datetime
import io
import logging
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, NoReturn
from unittest.mock import MagicMock, _patch, patch

from django.conf import settings
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import caches
from django.http import HttpRequest
from django.test import Client, SimpleTestCase, override_settings
from post_office.models import Email, EmailTemplate
from python_freeipa import exceptions

from core import mail_runs
from core.freeipa.auth_backend import (
    SESSION_CHECKED_AT_KEY,
    SESSION_CREDENTIAL_FINGERPRINT_KEY,
    SESSION_USERNAME_KEY,
)
from core.freeipa.exceptions import FreeIPAMisconfiguredError
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.mail_runner import process_mail_runs
from core.membership_log_side_effects import apply_membership_log_side_effects
from core.models import (
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
    FreeIPAPermissionGrant,
    MailRun,
    MembershipLog,
    MembershipType,
    MembershipTypeCategory,
)
from core.templated_email import bulk_save_emails, configured_email_template_names, queue_composed_email

# Expiry for fixtures that only need an active membership that never nears renewal.
FAR_FUTURE = datetime.datetime(2099, 1, 1, tzinfo=datetime.UTC)

_CAMEL_CASE_KEY = re.compile(r"[a-z0-9][A-Z]")


def capture_journal(test: SimpleTestCase) -> Callable[[], list[str]]:
    """Capture what the configured console handler prints, as production does, until the test ends.

    The returned function gives the lines since its last call, without their time stamps.
    """
    journal = io.StringIO()
    (handler,) = logging.getLogger("core").handlers
    test.enterContext(patch.object(handler, "stream", journal))

    def new_lines() -> list[str]:
        lines = [line.partition("] ")[2] or line for line in journal.getvalue().splitlines()]
        journal.seek(0)
        journal.truncate()
        return lines

    return new_lines


def no_such_user(*args: object, **kwargs: object) -> NoReturn:
    """A fake FreeIPA client's `user_show` for a uid no active user holds."""
    raise exceptions.NotFound(message="user not found", code=4001)


def ssh_public_key(comment: str = "", *, key_type: str = "ssh-ed25519", body: bytes = b"0" * 32) -> str:
    """A line FreeIPA takes as an SSH public key: the type, then a blob that starts with the same type."""
    blob = len(key_type).to_bytes(4) + key_type.encode() + body
    return f"{key_type} {base64.b64encode(blob).decode()} {comment}".rstrip()


def no_such_group(*args: object, **kwargs: object) -> NoReturn:
    """A fake FreeIPA client's `group_show` for a cn no group holds."""
    raise exceptions.NotFound(message="group not found", code=4001)


def login_as_freeipa(client: Client, username: str, *, fingerprint: str = "") -> None:
    """Log the test client in as a FreeIPA user, the way the FreeIPA auth backend leaves the session.

    The user must be patched (`patch_freeipa_users`) for the requests that follow. The default fingerprint
    is the one of a patched user without krbLastPwdChange; pass `fingerprint` for a user that has one.
    """
    session = client.session
    session[SESSION_USERNAME_KEY] = username
    session[SESSION_CREDENTIAL_FINGERPRINT_KEY] = fingerprint
    session[SESSION_CHECKED_AT_KEY] = int(time.time())
    session.save()


def make_freeipa_user(username: str, *, email: str | None = None, groups: list[str] | None = None) -> FreeIPAUser:
    """A FreeIPA user with just a uid, optional mail and group memberships."""
    user_data: dict[str, list[str]] = {"uid": [username], "memberof_group": list(groups or [])}
    if email is not None:
        user_data["mail"] = [email]
    return FreeIPAUser(username, user_data)


class _FreeIPAUsersPatch:
    """The `get` and `get_many` patches as one object: a context manager yielding the `get` mock, or `start`/`stop`."""

    def __init__(self, get_patch: _patch[MagicMock], get_many_patch: _patch[MagicMock]) -> None:
        self._get_patch = get_patch
        self._get_many_patch = get_many_patch

    def start(self) -> MagicMock:
        self._get_many_patch.start()
        return self._get_patch.start()

    def stop(self) -> None:
        self._get_patch.stop()
        self._get_many_patch.stop()

    def __enter__(self) -> MagicMock:
        return self.start()

    def __exit__(self, *_exc_info: object) -> None:
        self.stop()


def patch_freeipa_users(*users: FreeIPAUser) -> _FreeIPAUsersPatch:
    """Patch `FreeIPAUser.get` and `get_many` to return these users by username, and nobody else."""
    by_username = {user.username: user for user in users}
    return _FreeIPAUsersPatch(
        patch(
            "core.freeipa.user.FreeIPAUser.get",
            side_effect=lambda username, **_kwargs: by_username.get(username),
        ),
        patch(
            "core.freeipa.user.FreeIPAUser.get_many",
            side_effect=lambda usernames, **_kwargs: {
                username.lower(): by_username[username.lower()]
                for username in usernames
                if username.lower() in by_username
            },
        ),
    )


def patch_freeipa_groups(*groups: FreeIPAGroup) -> AbstractContextManager[MagicMock]:
    """Patch `FreeIPAGroup.get` to return these groups by cn, and None for any other group."""
    by_cn = {group.cn: group for group in groups}
    return patch(
        "core.freeipa.group.FreeIPAGroup.get",
        side_effect=lambda cn, **_kwargs: by_cn.get(cn),
    )


def patch_election_groups(*groups: FreeIPAGroup) -> AbstractContextManager[None]:
    """Patch the election services' group lookup (committee, eligible and exclusion groups) to serve these groups.

    Any other cn is "not found", as on a real server; build the committee with
    `FreeIPAGroup(settings.FREEIPA_ELECTION_COMMITTEE_GROUP, {"member_user": [...]})`.
    """
    by_cn = {group.cn: group for group in groups}

    def get_group(*, cn: str, require_fresh: bool = False) -> FreeIPAGroup:
        if cn not in by_cn:
            raise FreeIPAMisconfiguredError(f"FreeIPA group not found: {cn}")
        return by_cn[cn]

    @contextmanager
    def patched() -> Iterator[None]:
        with (
            patch("core.elections_eligibility.get_freeipa_group_for_elections", side_effect=get_group),
            patch("core.forms_elections.get_freeipa_group_for_elections", side_effect=get_group),
        ):
            yield

    return patched()


def request_with_session[R: HttpRequest](request: R, *, messages: bool = True) -> R:
    """Attach a saved session, and the messages storage unless `messages=False`, to a RequestFactory request."""
    SessionMiddleware(lambda _request: None).process_request(request)
    request.session.save()
    if messages:
        request._messages = FallbackStorage(request)  # type: ignore[attr-defined]
    return request


def deliver_mail_runs_inline() -> _patch:
    """Stand-in for the process_mail_runs timer: deliver each bulk run as soon as it is recorded."""
    start = mail_runs.start

    def start_and_deliver(**kwargs: Any) -> MailRun:
        run = start(**kwargs)
        process_mail_runs()
        return run

    return patch("core.mail_runs.start", side_effect=start_and_deliver)


def create_membership_log_with_side_effects(**kwargs: object) -> MembershipLog:
    """Create a MembershipLog and apply its side effects, as the product code does for each log write."""
    log = MembershipLog.objects.create(**kwargs)
    apply_membership_log_side_effects(log=log)
    return log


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


def record_template_contexts(test: SimpleTestCase) -> defaultdict[str, list[dict[str, object]]]:
    """Record, until the test ends, the render context each queue_templated_email call received.

    Keyed by template name. Email.context keeps only the de-duplication keys, so tests that check
    what a template was given (rather than what it rendered) read it here.
    """
    contexts: defaultdict[str, list[dict[str, object]]] = defaultdict(list)

    def record(**kwargs: Any) -> Email:
        contexts[kwargs["template_name"]].append(dict(kwargs["context"]))
        return queue_composed_email(**kwargs)

    patcher = patch("core.templated_email.queue_composed_email", side_effect=record)
    patcher.start()
    test.addCleanup(patcher.stop)
    return contexts


@dataclass
class FakeStartupFreeIPA:
    """In-memory FreeIPA groups (cn -> is fasGroup) and agreements behind the startup sync's calls."""

    groups: dict[str, bool]
    agreements: set[str]
    group_get: MagicMock
    group_create: MagicMock
    agreement_get: MagicMock
    agreement_create: MagicMock


@contextmanager
def fake_startup_freeipa(
    *, groups: dict[str, bool] | None = None, agreements: set[str] | None = None,
) -> Iterator[FakeStartupFreeIPA]:
    """Fake the FreeIPA calls of `ensure_membership_type_groups_exist`; creates update the fake state."""
    state_groups = dict(groups or {})
    state_agreements = set(agreements or ())

    def group_get(cn: str) -> SimpleNamespace | None:
        return SimpleNamespace(cn=cn, fas_group=state_groups[cn]) if cn in state_groups else None

    def group_create(cn: str, fas_group: bool = False) -> None:
        state_groups[cn] = fas_group

    def agreement_get(cn: str) -> SimpleNamespace | None:
        return SimpleNamespace(cn=cn) if cn in state_agreements else None

    def agreement_create(cn: str, *, description: str | None = None) -> None:
        state_agreements.add(cn)

    with (
        patch("core.startup.FreeIPAGroup.get", side_effect=group_get) as group_get_mock,
        patch("core.startup.FreeIPAGroup.create", side_effect=group_create) as group_create_mock,
        patch("core.startup.FreeIPAFASAgreement.get", side_effect=agreement_get) as agreement_get_mock,
        patch("core.startup.FreeIPAFASAgreement.create", side_effect=agreement_create) as agreement_create_mock,
    ):
        yield FakeStartupFreeIPA(
            state_groups, state_agreements, group_get_mock, group_create_mock, agreement_get_mock, agreement_create_mock,
        )


def seed_row[T: Candidate | ExclusionGroup | ExclusionGroupCandidate](model: type[T], **fields: object) -> T:
    """Create a row of a started election, which the model guards refuse.

    Fixtures build elections directly in their final status; this flips the election to
    draft with a queryset update (which skips the guards) just for the insert.
    """
    group = fields.get("exclusion_group")
    election = group.election if isinstance(group, ExclusionGroup) else fields["election"]
    assert isinstance(election, Election)
    status = Election.objects.values_list("status", flat=True).get(pk=election.pk)
    Election.objects.filter(pk=election.pk).update(status=Election.Status.draft)
    try:
        return model.objects.create(**fields)
    finally:
        Election.objects.filter(pk=election.pk).update(status=status)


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


_MEMBERSHIP_TYPE_DEFAULTS: dict[str, dict[str, object]] = {
    "individual": {
        "name": "Individual",
        "group_cn": "almalinux-individual",
        "category_id": "individual",
        "sort_order": 0,
        "enabled": True,
    },
    "mirror": {
        "name": "Mirror",
        "group_cn": "almalinux-mirror",
        "category_id": "mirror",
        "sort_order": 0,
        "enabled": True,
    },
}


def ensure_membership_type(code: str, **overrides: object) -> MembershipType:
    """Create or reset a common membership type to its test definition, with optional field overrides.

    Uses `update_or_create` because migrations already seed some codes with other values.
    The category must exist: call `ensure_core_categories()` first, as the tests that need it already do.
    """
    return MembershipType.objects.update_or_create(
        code=code,
        defaults={**_MEMBERSHIP_TYPE_DEFAULTS[code], **overrides},
    )[0]


def flood_default_cache_past_its_cap() -> None:
    """Fill the `default` cache until it has culled, as heavy traffic does.

    Flood keys sort after every real key family, so a cull removes the real ones first.
    """
    tiny_default = {**settings.CACHES["default"], "OPTIONS": {"MAX_ENTRIES": 10}}
    with override_settings(CACHES={**settings.CACHES, "default": tiny_default}):
        for i in range(40):
            caches["default"].set(f"zzz_flood_{i}", i)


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
