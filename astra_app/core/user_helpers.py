import logging
from collections.abc import Collection, Sequence

from core.avatar_providers import resolve_avatar_urls_for_users
from core.freeipa.user import FreeIPAUser
from core.logging_extras import current_exception_log_fields

logger = logging.getLogger(__name__)


def try_get_user(username: str, **get_options: bool) -> FreeIPAUser | None:
    """`FreeIPAUser.get` for display and recipient gathering, where one failed lookup must not abort a page or batch.

    A failure is logged and returned as None. Don't use it where None means "this user does not exist"
    and that decides access or changes data; there `FreeIPAUser.get` should raise.
    """
    try:
        return FreeIPAUser.get(username, **get_options)
    except Exception:
        logger.exception(
            "FreeIPA user lookup failed username=%s",
            username,
            extra=current_exception_log_fields(),
        )
        return None


def try_get_many(usernames: Collection[str], **get_options: bool) -> dict[str, FreeIPAUser]:
    """`FreeIPAUser.get_many` for display, with `try_get_user`'s contract: a failed batch is logged and returns {}."""
    try:
        return FreeIPAUser.get_many(usernames, **get_options)
    except Exception:
        logger.exception("FreeIPA batch user lookup failed", extra=current_exception_log_fields())
        return {}


def full_names_by_username(usernames: Collection[str]) -> dict[str, str]:
    """Full names of the users FreeIPA knows, keyed by lowercase username, in one batched lookup.

    Users FreeIPA doesn't return (deleted, or the service is down) are absent, so callers pick their own fallback.
    """
    return {username: user.full_name for username, user in try_get_many(usernames).items()}


def user_list_items(users: Sequence[FreeIPAUser]) -> list[dict[str, str]]:
    """The `{username, full_name, avatar_url}` items of the paged user lists."""
    avatar_url_by_username, _resolved, _fallbacks = resolve_avatar_urls_for_users(list(users), width=50, height=50)
    return [
        {
            "username": user.username,
            "full_name": user.full_name,
            # The avatar map is keyed by the normalized (lowercase) username.
            "avatar_url": avatar_url_by_username.get(user.username.lower(), ""),
        }
        for user in users
    ]


def user_list_items_for_usernames(usernames: Sequence[str]) -> list[dict[str, str]]:
    """`user_list_items` in `usernames` order; users FreeIPA no longer knows keep a blank name and avatar."""
    users_by_username = try_get_many(usernames)
    items_by_username = {item["username"]: item for item in user_list_items(list(users_by_username.values()))}
    return [
        items_by_username.get(username, {"username": username, "full_name": "", "avatar_url": ""})
        for username in usernames
    ]
