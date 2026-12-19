import re
from collections.abc import Collection

from django.core.cache import cache

from core.freeipa.client import with_freeipa_service_client_retry
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.freeipa.utils import _directory_user_rows, _users_snapshot_cache_key, get_attr_ci

# Short because user changes made outside Astra are only picked up on expiry.
_SNAPSHOT_CACHE_TTL_SECONDS = 60
_NAME_SEARCH_SEPARATOR_RE = re.compile(r"[^0-9a-z]+")
_SNAPSHOT_USER_ATTRS = (
    "displayname",
    "gecos",
    "cn",
    "givenname",
    "sn",
    "mail",
    "fasIsPrivate",
)


def normalize_user_search_query(query: str) -> str:
    return " ".join(query.lower().split())


def user_matches_search_query(
    *,
    normalized_query: str,
    username: str,
    full_name: str,
) -> bool:
    if not normalized_query:
        return False

    if normalized_query in username.lower():
        return True

    normalized_full_name = full_name.lower()
    if normalized_query in normalized_full_name:
        return True

    normalized_query_for_name = " ".join(_NAME_SEARCH_SEPARATOR_RE.sub(" ", normalized_query).split())
    if not normalized_query_for_name:
        return False

    normalized_full_name_for_name = " ".join(_NAME_SEARCH_SEPARATOR_RE.sub(" ", normalized_full_name).split())
    if normalized_query_for_name in normalized_full_name_for_name:
        return True

    if " " not in normalized_query_for_name:
        return False

    query_tokens = [token for token in normalized_query_for_name.split(" ") if token]
    if len(query_tokens) < 2:
        return False

    name_tokens = [token for token in normalized_full_name_for_name.split(" ") if token]
    if len(name_tokens) < 2:
        return False

    # Support first-name + remaining-initials queries like "alex ir".
    if not name_tokens[0].startswith(query_tokens[0]):
        return False

    trailing_initials = "".join(token[0] for token in name_tokens[1:] if token)
    if not trailing_initials:
        return False

    trailing_initials_query = "".join(query_tokens[1:])
    if not trailing_initials_query:
        return False

    return trailing_initials.startswith(trailing_initials_query)


def _snapshot_user_data(*, username: str, user_data: dict[str, object]) -> dict[str, object]:
    snapshot_data: dict[str, object] = {"uid": [username]}
    for key in _SNAPSHOT_USER_ATTRS:
        value = get_attr_ci(user_data, key)
        if value is not None:
            snapshot_data[key] = list(value) if isinstance(value, list) else value
    return snapshot_data


def _user_find_rows(**kwargs: object) -> list[dict[str, object]]:
    """Run user_find; directory listings degrade to empty instead of failing the page.

    The retry wrapper has already logged the failure and fed the circuit breaker.
    """

    # `o_all`: the default attribute set omits the FAS `fasIsPrivate`, and without it private users
    # would be listed unredacted (real name, email-hash avatar).
    try:
        result = with_freeipa_service_client_retry(
            FreeIPAUser.get_client,
            lambda client: client.user_find(o_all=True, o_no_members=True, o_timelimit=0, **kwargs),
        )
    except Exception:  # noqa: BLE001  the retry wrapper logged it; the directory search degrades to no rows
        return []
    rows = result.get("result") if isinstance(result, dict) else None
    return rows if isinstance(rows, list) else []


def snapshot_freeipa_users(*, respect_privacy: bool = True) -> list[FreeIPAUser]:
    # Raw rows are cached (not users) so privacy is still applied per call. Empty results
    # are not cached: they may be a degraded FreeIPA, and the next request should retry.
    rows = cache.get(_users_snapshot_cache_key())
    if rows is None:
        rows = _user_find_rows(o_sizelimit=0)
        if rows:
            cache.set(_users_snapshot_cache_key(), rows, timeout=_SNAPSHOT_CACHE_TTL_SECONDS)
    users = [
        FreeIPAUser(
            username,
            _snapshot_user_data(username=username, user_data=user_data),
            respect_privacy=respect_privacy,
        )
        for username, user_data in _directory_user_rows(rows)
    ]
    users.sort(key=lambda user: user.username.lower())
    return users


def search_freeipa_groups(
    query: str,
    *,
    fas_only: bool = True,
    member_usernames: Collection[str] = (),
) -> list[FreeIPAGroup]:
    """Groups whose cn or description contains the query, sorted by cn.

    Sorting happens before callers truncate, so a limited result is the alphabetical first N.
    `member_usernames` also matches the groups those users belong to or sponsor.
    """
    q_lower = query.lower()
    usernames = set(member_usernames)
    groups = [
        group
        for group in FreeIPAGroup.all()
        if (group.fas_group or not fas_only)
        and (
            q_lower in group.cn.lower()
            or q_lower in group.description.lower()
            or not usernames.isdisjoint(group.members)
            or not usernames.isdisjoint(group.sponsors)
        )
    ]
    groups.sort(key=lambda group: group.cn.lower())
    return groups


def search_freeipa_users(
    *,
    query: str,
    limit: int,
    exclude_usernames: Collection[str] | None = None,
) -> list[FreeIPAUser]:
    normalized_query = normalize_user_search_query(query)
    if not normalized_query:
        return []

    excluded = {username for username in (exclude_usernames or []) if username}
    fetch_limit = limit + len(excluded)
    if fetch_limit <= 0:
        return []

    candidate_rows = _user_find_rows(a_criteria=normalized_query, o_sizelimit=fetch_limit)
    query_tokens = normalized_query.split(" ")
    if not candidate_rows and len(query_tokens) > 1:
        # FreeIPA matches the criteria as one substring, so "alex ir" finds
        # nothing; retry on the first token and filter by full name below.
        candidate_rows = _user_find_rows(a_criteria=query_tokens[0], o_sizelimit=fetch_limit)

    matches: list[FreeIPAUser] = []
    matched_usernames: set[str] = set()
    for username, user_data in _directory_user_rows(candidate_rows):
        if username in matched_usernames:
            continue

        if username in excluded:
            continue

        user = FreeIPAUser(username, user_data)
        if not user_matches_search_query(
            normalized_query=normalized_query,
            username=user.username,
            full_name=user.full_name,
        ):
            continue

        matches.append(user)
        matched_usernames.add(username)
        if len(matches) >= limit:
            break

    matches.sort(key=lambda user: str(user.username).lower())
    return matches[:limit]
