import logging
from collections.abc import Callable, Collection
from functools import wraps
from typing import Concatenate

from django.http import Http404, HttpRequest, HttpResponse

from core.logging_extras import current_exception_log_fields
from core.views_utils import json_error

ASTRA_ADD_MEMBERSHIP = "astra.add_membership"
ASTRA_CHANGE_MEMBERSHIP = "astra.change_membership"
ASTRA_DELETE_MEMBERSHIP = "astra.delete_membership"
ASTRA_VIEW_MEMBERSHIP = "astra.view_membership"

ASTRA_ADD_SEND_MAIL = "astra.add_sendmail"
# System templates (those named in settings) render login links and voting credentials, so
# rewriting them is stronger than sending mail. Superusers hold it implicitly; nobody is granted
# it by default.
ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE = "astra.change_system_email_template"

ASTRA_ADD_ELECTION = "astra.add_election"

ASTRA_VIEW_USER_DIRECTORY = "astra.view_user_directory"

# Every permission that can be granted, with what it allows as the admin reads it.
PERMISSION_DESCRIPTIONS: dict[str, str] = {
    ASTRA_VIEW_MEMBERSHIP: (
        "See memberships and their history, all organizations, committee notes, the audit log, "
        "meeting minutes, sponsors and statistics. Changes nothing."
    ),
    ASTRA_ADD_MEMBERSHIP: (
        "Decide on membership requests, send invitations, edit any organization, and create organizations "
        "and request memberships for them. Can write committee notes."
    ),
    ASTRA_CHANGE_MEMBERSHIP: (
        "Edit any organization and choose its representative, and set the dues when approving a sponsorship. "
        "Can write committee notes. Changing or ending a membership also needs astra.delete_membership."
    ),
    ASTRA_DELETE_MEMBERSHIP: (
        "Edit or delete any organization. Can write committee notes. "
        "Changing or ending a membership also needs astra.change_membership."
    ),
    ASTRA_ADD_SEND_MAIL: (
        "Send email with Send Mail, and create, edit and delete email templates other than the system ones."
    ),
    ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE: (
        "Edit the emails Astra sends by itself, which carry sign-in links and voting credentials, and each "
        "membership type's approval mail, and replace or delete the images they use. "
        "Editing templates also needs astra.add_sendmail. With astra.add_election, write an election's voting email."
    ),
    ASTRA_ADD_ELECTION: "Create and run elections, see drafts and the turnout report, and search groups.",
    ASTRA_VIEW_USER_DIRECTORY: "See the list of all users, and find people and organizations in the search.",
}

MEMBERSHIP_PERMISSIONS: frozenset[str] = frozenset(
    {
        ASTRA_ADD_MEMBERSHIP,
        ASTRA_CHANGE_MEMBERSHIP,
        ASTRA_DELETE_MEMBERSHIP,
        ASTRA_VIEW_MEMBERSHIP,
    }
)

MEMBERSHIP_MANAGE_PERMISSIONS: frozenset[str] = frozenset(
    {
        ASTRA_ADD_MEMBERSHIP,
        ASTRA_CHANGE_MEMBERSHIP,
        ASTRA_DELETE_MEMBERSHIP,
    }
)

MEMBERSHIP_REVIEW_PERMISSION_MAP: dict[str, str] = {
    "membership_can_add": ASTRA_ADD_MEMBERSHIP,
    "membership_can_change": ASTRA_CHANGE_MEMBERSHIP,
    "membership_can_delete": ASTRA_DELETE_MEMBERSHIP,
    "membership_can_view": ASTRA_VIEW_MEMBERSHIP,
    "send_mail_can_add": ASTRA_ADD_SEND_MAIL,
}


logger = logging.getLogger(__name__)


type _JsonView[**P, R: HttpResponse] = Callable[Concatenate[HttpRequest, P], R]


def json_permission_required[**P, R: HttpResponse](
    permission: str,
) -> Callable[[_JsonView[P, R]], _JsonView[P, HttpResponse]]:
    """Decorator for JSON endpoints that require a single Django permission.

    This returns a JSON 403 response instead of redirecting or rendering HTML.
    Authentication is enforced by LoginRequiredMiddleware.
    """
    return json_permission_required_any({permission})


def json_permission_required_any[**P, R: HttpResponse](
    permissions: Collection[str],
) -> Callable[[_JsonView[P, R]], _JsonView[P, HttpResponse]]:
    """Decorator for JSON endpoints that accept any one of several permissions."""

    perms = tuple(permissions)
    if not perms:
        raise ValueError("permissions must not be empty")

    def decorator(view_func: _JsonView[P, R]) -> _JsonView[P, HttpResponse]:
        @wraps(view_func)
        def wrapper(request: HttpRequest, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
            if not _has_any_permission(user=request.user, permissions=perms):
                return json_error("Permission denied.", status=403)
            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator


def page_permission_required_any[**P, R: HttpResponse](
    permissions: Collection[str],
) -> Callable[[_JsonView[P, R]], _JsonView[P, R]]:
    """Decorator for page views that accept any one of several permissions.

    Users without one get a 404, as for every page they may not see; redirecting them elsewhere
    sends them to pages that may be hidden from them as well.
    """

    perms = tuple(permissions)
    if not perms:
        raise ValueError("permissions must not be empty")

    def decorator(view_func: _JsonView[P, R]) -> _JsonView[P, R]:
        @wraps(view_func)
        def wrapper(request: HttpRequest, *args: P.args, **kwargs: P.kwargs) -> R:
            if not _has_any_permission(user=request.user, permissions=perms):
                raise Http404
            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator


def has_any_membership_permission(user: object) -> bool:
    return _has_any_permission(user=user, permissions=MEMBERSHIP_PERMISSIONS)


def has_any_membership_manage_permission(user: object) -> bool:
    return _has_any_permission(user=user, permissions=MEMBERSHIP_MANAGE_PERMISSIONS)


def can_view_user_directory(user: object) -> bool:
    return has_permission(user=user, permission=ASTRA_VIEW_USER_DIRECTORY)


def membership_review_permissions(user: object) -> dict[str, bool]:
    permissions = {
        key: has_permission(user=user, permission=perm)
        for key, perm in MEMBERSHIP_REVIEW_PERMISSION_MAP.items()
    }

    # Any manage grant lets a reviewer write notes and vote, and counts as an effective view grant.
    permissions["membership_can_write"] = (
        permissions["membership_can_add"]
        or permissions["membership_can_change"]
        or permissions["membership_can_delete"]
    )
    permissions["membership_can_view"] = permissions["membership_can_view"] or permissions["membership_can_write"]
    # Managing an existing membership (edit expiry, terminate) needs both change and delete.
    permissions["membership_can_manage"] = permissions["membership_can_change"] and permissions["membership_can_delete"]

    return permissions


def has_permission(*, user: object, permission: str) -> bool:
    try:
        return bool(user.has_perm(permission))
    except (AttributeError, TypeError):
        # Template context processors and tests may pass user-like stubs.
        return False
    except Exception:
        logger.exception(
            "Unexpected error in has_permission for permission=%r",
            permission,
            extra=current_exception_log_fields(),
        )
        return False


def _has_any_permission(*, user: object, permissions: Collection[str]) -> bool:
    for perm in permissions:
        if has_permission(user=user, permission=perm):
            return True
    return False
