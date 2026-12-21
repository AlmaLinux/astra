import logging
from typing import Literal

from django.conf import settings
from django.core.cache import cache
from python_freeipa import exceptions

from core.freeipa.circuit_breaker import elections_freeipa_breaker, is_freeipa_availability_error
from core.freeipa.client import with_freeipa_service_client_retry
from core.freeipa.exceptions import (
    FreeIPAMisconfiguredError,
    FreeIPAOperationFailed,
    FreeIPAUnavailableError,
)
from core.freeipa.user import _FreeIPAClientMixin
from core.freeipa.utils import (
    _clean_str_list,
    _compact_repr,
    _group_cache_key,
    _group_missing_cache_key,
    _groups_list_cache_key,
    _raise_if_freeipa_failed,
    first_attr_ci,
    invalidate_group_cache,
    invalidate_groups_list_cache,
    invalidate_user_cache,
    invalidate_users_list_cache,
)
from core.ipa_user_attrs import _add_change, _add_change_list_setattr
from core.logging_extras import current_exception_log_fields

logger = logging.getLogger("core.backends")

# Short, since only `create` and group writes drop a miss (groups made elsewhere appear after it).
_MISSING_CACHE_SECONDS = 60


def get_freeipa_group_for_elections(*, cn: str, require_fresh: bool = False) -> FreeIPAGroup:
    """Fetch a FreeIPA group for elections-critical checks.

    Uses a circuit breaker to fail closed when FreeIPA is unavailable and
    distinguishes missing groups from transient failures.
    """

    if not cn:
        raise FreeIPAMisconfiguredError("FreeIPA group cn is required")

    if elections_freeipa_breaker.is_open():
        raise FreeIPAUnavailableError("FreeIPA circuit breaker is open")

    cache_key = _group_cache_key(cn)
    if not require_fresh:
        cached_data = cache.get(cache_key)
        if cached_data is not None:
            return FreeIPAGroup(cn, cached_data)

    # Claimed only now so a cache hit doesn't waste the half-open probe.
    if not elections_freeipa_breaker.allow_request():
        raise FreeIPAUnavailableError("FreeIPA circuit breaker is open")

    try:
        result = with_freeipa_service_client_retry(
            FreeIPAGroup.get_client,
            lambda client: client.group_find(o_cn=cn, o_all=True, o_no_members=False),
        )
    except Exception as exc:
        if is_freeipa_availability_error(exc):
            elections_freeipa_breaker.record_failure()
            logger.exception(
                "FreeIPA elections group lookup failed cn=%s: %s",
                cn,
                exc,
                extra=current_exception_log_fields(),
            )
            raise FreeIPAUnavailableError("FreeIPA group lookup failed") from exc
        raise

    if not isinstance(result, dict) or result.get("count", 0) <= 0:
        raise FreeIPAMisconfiguredError(f"FreeIPA group not found: {cn}")

    group_data = (result.get("result") or [None])[0]
    if not isinstance(group_data, dict):
        raise FreeIPAMisconfiguredError(f"FreeIPA group not found: {cn}")

    elections_freeipa_breaker.reset()

    cache.set(cache_key, group_data)
    return FreeIPAGroup(cn, group_data)


def resolve_materialized_team_leads_usernames() -> set[str]:
    source_group_cn = settings.MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN
    source_group = FreeIPAGroup.get(source_group_cn)
    if source_group is None:
        raise FreeIPAMisconfiguredError(f"FreeIPA group not found: {source_group_cn}")

    usernames: set[str] = set()
    for child_cn in sorted(set(source_group.member_groups), key=str.lower):
        child_group = FreeIPAGroup.get(child_cn)
        if child_group is None:
            raise FreeIPAMisconfiguredError(f"FreeIPA group not found: {child_cn}")
        usernames.update(child_group.sponsors)
    return usernames


def sync_materialized_team_leads_group(*, dry_run: bool = False) -> dict[str, object]:
    source_group_cn = settings.MATERIALIZED_TEAM_LEADS_SOURCE_GROUP_CN
    destination_group_cn = settings.MATERIALIZED_TEAM_LEADS_DESTINATION_GROUP_CN
    desired_usernames = resolve_materialized_team_leads_usernames()
    destination_group = FreeIPAGroup.get(destination_group_cn)
    create_destination = destination_group is None
    if destination_group is None:
        if not dry_run:
            created_group = FreeIPAGroup.create(
                destination_group_cn,
                fas_group=False,
            )
            if created_group is None:
                raise FreeIPAOperationFailed(f"Failed to create FreeIPA group: {destination_group_cn}")
            destination_group = created_group
        else:
            destination_group = FreeIPAGroup(
                destination_group_cn,
                {
                    "cn": [destination_group_cn],
                    "member_user": [],
                    "member_group": [],
                    "membermanager_user": [],
                    "membermanager_group": [],
                },
            )

    current_usernames = set(destination_group.members)
    add_members = sorted(desired_usernames - current_usernames, key=str.lower)
    remove_members = sorted(current_usernames - desired_usernames, key=str.lower)
    remove_member_groups = sorted(set(destination_group.member_groups), key=str.lower)
    remove_sponsors = sorted(set(destination_group.sponsors), key=str.lower)
    remove_sponsor_groups = sorted(set(destination_group.sponsor_groups), key=str.lower)
    report: dict[str, object] = {
        "dry_run": dry_run,
        "source_group_cn": source_group_cn,
        "destination_group_cn": destination_group_cn,
        "create_destination": create_destination,
        "add_members": add_members,
        "remove_members": remove_members,
        "remove_member_groups": remove_member_groups,
        "remove_sponsors": remove_sponsors,
        "remove_sponsor_groups": remove_sponsor_groups,
    }

    if dry_run:
        return report

    for username in remove_members:
        destination_group.remove_member(username)
    for group_cn in remove_member_groups:
        destination_group.remove_member_group(group_cn)
    for username in remove_sponsors:
        destination_group.remove_sponsor(username)
    for group_cn in remove_sponsor_groups:
        destination_group.remove_sponsor_group(group_cn)
    for username in add_members:
        destination_group.add_member(username)

    return report


class FreeIPAGroup(_FreeIPAClientMixin):
    """
    A non-persistent group object backed by FreeIPA.
    """

    def __init__(self, cn, group_data=None):
        self.cn = str(cn).strip() if cn else ""
        self._group_data = group_data or {}
        self._recursive_member_usernames_cache: set[str] | None = None

        description = self._group_data.get('description', None)
        if isinstance(description, list):
            description = description[0] if description else None
        self.description = str(description).strip() if description else ""

        self.members = _clean_str_list(self._group_data.get('member_user', []))

        self.member_groups = _clean_str_list(self._group_data.get('member_group', []))

        # Groups this one is nested in, directly or through others.
        self.parent_groups = _clean_str_list(self._group_data.get("memberof_group", [])) + _clean_str_list(
            self._group_data.get("memberofindirect_group", [])
        )

        sponsors = None
        for key in ("membermanager_user", "membermanager", "membermanageruser_user"):
            if key in self._group_data:
                sponsors = self._group_data.get(key)
                break
        self.sponsors = _clean_str_list(sponsors)

        self.sponsor_groups = _clean_str_list(self._group_data.get("membermanager_group", []))

        fas_url = self._group_data.get('fasurl', None)
        if isinstance(fas_url, list):
            fas_url = fas_url[0] if fas_url else None
        self.fas_url = fas_url

        fas_mailing_list = self._group_data.get('fasmailinglist', None)
        if isinstance(fas_mailing_list, list):
            fas_mailing_list = fas_mailing_list[0] if fas_mailing_list else None
        self.fas_mailing_list = fas_mailing_list

        self.fas_irc_channels = _clean_str_list(self._group_data.get('fasircchannel', []))

        fas_discussion_url = self._group_data.get('fasdiscussionurl', None)
        if isinstance(fas_discussion_url, list):
            fas_discussion_url = fas_discussion_url[0] if fas_discussion_url else None
        self.fas_discussion_url = fas_discussion_url

        fasgroup_field = self._group_data.get('fasgroup', None)
        if isinstance(fasgroup_field, list):
            fasgroup_field = fasgroup_field[0] if fasgroup_field else None
        if fasgroup_field is not None:
            if isinstance(fasgroup_field, bool):
                self.fas_group = bool(fasgroup_field)
            else:
                s = str(fasgroup_field).strip().upper()
                self.fas_group = s in {"TRUE", "T", "YES", "Y", "1", "ON"}
        else:
            object_classes = _clean_str_list(self._group_data.get('objectclass', []))
            self.fas_group = 'fasgroup' in [oc.lower() for oc in object_classes]

    def __str__(self):
        return self.cn

    @property
    def lineage(self) -> tuple[str, ...]:
        """This group's cn followed by every group it is nested in."""
        return (self.cn, *self.parent_groups)

    @classmethod
    def all(cls):
        """
        Returns a list of all groups from FreeIPA.
        """

        def _fetch_groups() -> list[dict[str, object]]:
            result = with_freeipa_service_client_retry(
                cls.get_client,
                lambda client: client.group_find(o_all=True, o_no_members=False, o_sizelimit=0, o_timelimit=0),
            )
            return result.get('result', [])

        try:
            groups = cache.get_or_set(_groups_list_cache_key(), _fetch_groups) or []
            return [cls(g['cn'][0], g) for g in groups]
        except Exception as e:
            logger.exception(
                f"Failed to list groups: {e}",
                extra=current_exception_log_fields(),
            )
            return []

    @classmethod
    def is_cached(cls, cn: str) -> bool:
        """Whether `get(cn)` would answer without calling FreeIPA, so callers can charge a budget for real lookups only."""
        return cache.get(_group_cache_key(cn)) is not None or cache.get(_group_missing_cache_key(cn)) is not None

    @classmethod
    def get(cls, cn):
        """
        Fetch a single group by cn.

        A cn FreeIPA does not have is remembered for `_MISSING_CACHE_SECONDS`, so a made-up name
        costs one lookup, not one per request. `create` and every group write drop the mark.
        """
        if not cn or not str(cn).strip():
            # FreeIPA reads an empty cn filter as "any group" and would return an arbitrary one.
            raise ValueError("A group cn is required")

        cache_key = _group_cache_key(cn)
        cached_data = cache.get(cache_key)

        if cached_data is not None:
            return cls(cn, cached_data)
        if cache.get(_group_missing_cache_key(cn)) is not None:
            return None

        # Failures propagate (the retry helper logs them): only an empty result means the group is missing.
        result = with_freeipa_service_client_retry(
            cls.get_client,
            lambda client: client.group_find(o_cn=cn, o_all=True, o_no_members=False),
        )
        if result['count'] > 0:
            group_data = result['result'][0]
            cache.set(cache_key, group_data)
            return cls(cn, group_data)
        cache.set(_group_missing_cache_key(cn), True, timeout=_MISSING_CACHE_SECONDS)
        return None

    @classmethod
    def create(cls, cn, description=None, fas_group: bool = False):
        """
        Create a new group in FreeIPA. If `fas_group` is True, attempt to
        request the fasGroup objectClass at creation time.
        """
        try:
            kwargs = {}
            if description:
                kwargs['o_description'] = description

            if fas_group:
                kwargs['fasgroup'] = True

            with_freeipa_service_client_retry(
                cls.get_client,
                lambda client: client.group_add(cn, **kwargs),
            )
            invalidate_groups_list_cache()
            # An earlier lookup may have marked the cn as missing.
            invalidate_group_cache(cn)
            return cls.get(cn)
        except Exception:
            logger.exception(
                "Failed to create group cn=%s",
                cn,
                extra=current_exception_log_fields(),
            )
            raise

    def save(self):
        """
        Updates the group data in FreeIPA.
        """

        setattrs: list[str] = []
        addattrs: list[str] = []
        delattrs: list[str] = []
        # The FAS attributes are plugin schema, so they go through setattr.
        for attr, new_value in (
            ("description", self.description),
            ("fasurl", self.fas_url),
            ("fasmailinglist", self.fas_mailing_list),
            ("fasdiscussionurl", self.fas_discussion_url),
        ):
            _add_change(
                setattrs=setattrs,
                delattrs=delattrs,
                attr=attr,
                current_value=first_attr_ci(self._group_data, attr),
                new_value=new_value,
            )
        _add_change_list_setattr(
            addattrs=addattrs,
            setattrs=setattrs,
            delattrs=delattrs,
            attr="fasircchannel",
            current_values=self._group_data.get("fasircchannel", []),
            new_values=list(self.fas_irc_channels or []),
        )
        if not (setattrs or addattrs or delattrs):
            return

        kwargs = {
            key: values
            for key, values in (("o_setattr", setattrs), ("o_addattr", addattrs), ("o_delattr", delattrs))
            if values
        }
        try:
            with_freeipa_service_client_retry(
                self.get_client,
                lambda client: client.group_mod(self.cn, **kwargs),
            )
        except exceptions.BadRequest as e:
            # The retry wrapper has logged it; a no-op still refreshes the cache below.
            if "no modifications to be performed" not in str(e).lower():
                raise

        invalidate_group_cache(self.cn)
        invalidate_groups_list_cache()
        try:
            FreeIPAGroup.get(self.cn)
        except Exception:  # noqa: BLE001, S110  only re-warms the cache; the retry wrapper logged it and the change succeeded
            pass

    def rename(self, new_cn: str) -> None:
        """Rename the group in FreeIPA.

        FreeIPA rewrites DN-based references (members, sponsors, agreements),
        but our cached users and groups embed the old name, so drop them.
        """
        old_cn = self.cn
        # Resolve members while the old name still exists in FreeIPA.
        affected_usernames = self.member_usernames_recursive() | set(self.sponsors)
        with_freeipa_service_client_retry(
            self.get_client,
            lambda client: client.group_mod(old_cn, o_rename=new_cn),
        )
        # Callers rely on cn changing only once FreeIPA has accepted the rename.
        self.cn = new_cn

        invalidate_groups_list_cache()
        invalidate_users_list_cache()
        # Child groups list the old name in memberof; parents and groups this one
        # sponsors are found in a fresh listing by the new name.
        affected_groups = {old_cn, new_cn, *self.member_groups}
        for group in FreeIPAGroup.all():
            if new_cn in group.member_groups or new_cn in group.sponsor_groups:
                affected_groups.add(group.cn)
        for cn in affected_groups:
            invalidate_group_cache(cn)
        for username in affected_usernames:
            invalidate_user_cache(username)

    def delete(self):
        """
        Delete the group from FreeIPA.
        First remove all members, then delete the group.
        """
        try:
            if self.members:
                res = with_freeipa_service_client_retry(
                    self.get_client,
                    lambda client: client.group_remove_member(self.cn, o_user=self.members),
                )
                _raise_if_freeipa_failed(res, action="group_remove_member", subject=f"group={self.cn}")
                for username in self.members:
                    invalidate_user_cache(username)

            if self.member_groups:
                res = with_freeipa_service_client_retry(
                    self.get_client,
                    lambda client: client.group_remove_member(self.cn, o_group=self.member_groups),
                )
                _raise_if_freeipa_failed(res, action="group_remove_member", subject=f"group={self.cn}")

            with_freeipa_service_client_retry(
                self.get_client,
                lambda client: client.group_del(self.cn),
            )
            invalidate_group_cache(self.cn)
            invalidate_groups_list_cache()
        except Exception:
            logger.exception(
                "Failed to delete group cn=%s",
                self.cn,
                extra=current_exception_log_fields(),
            )
            raise

    def _change_membership(self, *, add: bool, sponsor: bool, kind: Literal["user", "group"], name: str) -> object:
        """Apply one member or sponsor (member manager) change and drop the caches it makes stale."""

        verb = "add" if add else "remove"
        if sponsor:
            action = f"group_{verb}_member_manager"
            result = self._mutate(
                lambda client: self._rpc(client, action, [self.cn], {kind: [name]}),
                action=action,
                subject=f"group={self.cn} {kind}={name}",
            )
        else:
            action = f"group_{verb}_member"
            result = self._mutate(
                lambda client: (client.group_add_member if add else client.group_remove_member)(
                    self.cn, **{f"o_{kind}": [name]}
                ),
                action=action,
                subject=f"group={self.cn} {kind}={name}",
            )

        invalidate_group_cache(self.cn)
        invalidate_groups_list_cache()
        if sponsor:
            return result

        self._recursive_member_usernames_cache = None
        if kind == "user":
            invalidate_user_cache(name)
        else:
            # Nesting changes the parent's indirect membership of the child group
            # and of every user below it (memberofindirect_group).
            try:
                child = FreeIPAGroup.get(name)
                if child is not None:
                    for username in child.member_usernames_recursive():
                        invalidate_user_cache(username)
            except Exception:
                # Cache hygiene after a change FreeIPA already accepted; it must not report that change as failed.
                logger.exception(
                    "Failed to invalidate member caches after nesting change group=%s child=%s",
                    self.cn,
                    name,
                    extra=current_exception_log_fields(),
                )
            invalidate_group_cache(name)
        return result

    def _change_user_membership(self, username: str, *, add: bool) -> None:
        from core.freeipa.user import FreeIPAUser

        result = self._change_membership(add=add, sponsor=False, kind="user", name=username)

        # FreeIPA has reported success without applying the change; re-read both
        # sides so callers never act on a membership that did not happen.
        fresh_group = FreeIPAGroup.get(self.cn)
        fresh_user = FreeIPAUser.get(username, respect_privacy=False)
        if (fresh_group is not None and (username in fresh_group.members) != add) or (
            fresh_user is not None and (self.cn in fresh_user.groups_list) != add
        ):
            action = "group_add_member" if add else "group_remove_member"
            state = "not present" if add else "still present"
            message = (
                f"FreeIPA {action} reported success but membership {state} after refresh "
                f"(group={self.cn} user={username} response={_compact_repr(result)})"
            )
            logger.error(message)
            raise FreeIPAOperationFailed(message)

    def add_member(self, username: str) -> None:
        self._change_user_membership(username, add=True)

    def remove_member(self, username: str) -> None:
        self._change_user_membership(username, add=False)

    def add_sponsor(self, username: str) -> None:
        if username.strip():
            self._change_membership(add=True, sponsor=True, kind="user", name=username.strip())

    def remove_sponsor(self, username: str) -> None:
        if username.strip():
            self._change_membership(add=False, sponsor=True, kind="user", name=username.strip())

    def add_sponsor_group(self, group_cn: str) -> None:
        if group_cn:
            self._change_membership(add=True, sponsor=True, kind="group", name=group_cn)

    def remove_sponsor_group(self, group_cn: str) -> None:
        if group_cn:
            self._change_membership(add=False, sponsor=True, kind="group", name=group_cn)

    def add_member_group(self, group_cn: str) -> None:
        if group_cn:
            self._change_membership(add=True, sponsor=False, kind="group", name=group_cn)

    def remove_member_group(self, group_cn: str) -> None:
        if group_cn:
            self._change_membership(add=False, sponsor=False, kind="group", name=group_cn)

    def member_usernames_recursive(self, *, fas_only: bool = False) -> set[str]:
        if not fas_only:
            cached = self._recursive_member_usernames_cache
            if cached is not None:
                return set(cached)
        users = self._member_usernames_recursive(visited=set(), fas_only=fas_only)
        if not fas_only:
            self._recursive_member_usernames_cache = set(users)
        return users

    def _member_usernames_recursive(self, *, visited: set[str], fas_only: bool) -> set[str]:
        cn = self.cn
        key = cn.lower()
        if key and key in visited:
            return set()
        if key:
            visited.add(key)

        if fas_only and not self.fas_group:
            return set()

        users: set[str] = set(self.members)
        for child_cn in sorted(set(self.member_groups), key=str.lower):
            child = FreeIPAGroup.get(child_cn)
            if child is None:
                continue
            if fas_only and not child.fas_group:
                continue
            try:
                users |= child._member_usernames_recursive(visited=visited, fas_only=fas_only)
            except Exception:
                logger.exception(
                    "Failed to expand nested group members parent=%s child=%s",
                    self.cn,
                    child_cn,
                    extra=current_exception_log_fields(),
                )
                continue
        return users

    def member_count_recursive(self, *, fas_only: bool = False) -> int:
        if not fas_only and self._recursive_member_usernames_cache is not None:
            return len(self._recursive_member_usernames_cache)
        return len(self.member_usernames_recursive(fas_only=fas_only))


__all__ = [
    "FreeIPAGroup",
    "get_freeipa_group_for_elections",
    "resolve_materialized_team_leads_usernames",
    "sync_materialized_team_leads_group",
]
