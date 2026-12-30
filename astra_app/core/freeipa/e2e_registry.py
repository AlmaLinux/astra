import datetime
from collections.abc import Callable, Iterable
from copy import deepcopy
from typing import Literal, cast

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.signals import setting_changed
from django.dispatch import receiver
from python_freeipa import ClientMeta, exceptions

from core.freeipa.utils import (
    invalidate_agreement_cache,
    invalidate_agreements_list_cache,
    invalidate_group_cache,
    invalidate_groups_list_cache,
    invalidate_user_cache,
    invalidate_users_list_cache,
)
from core.text import normalize_str

E2E_FREEIPA_REGULAR_USERNAMES = tuple(f"regular{index:02d}" for index in range(1, 61))
E2E_FREEIPA_USERNAMES = (*E2E_FREEIPA_REGULAR_USERNAMES, "regular", "admin")

type E2ERegistry = dict[str, dict[str, object]]
type E2ERegistryKind = Literal["users", "stageusers", "groups", "agreements"]

# Attributes freeipa-fas declares as DateTime params, and the formats ipalib's DateTime accepts
# (the first is LDAP generalized time, which is also how the server returns them).
_DATETIME_ATTRS = frozenset({"fascreationtime"})
_DATETIME_ACCEPTED_FORMATS = (
    "%Y%m%d%H%M%SZ",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%MZ",
    "%Y-%m-%dZ",
    "%Y-%m-%d %H:%M:%SZ",
    "%Y-%m-%d %H:%MZ",
)
_FREEIPA_CONVERSION_ERROR_CODE = 3008


def is_e2e_fake_freeipa_enabled() -> bool:
    return settings.ASTRA_E2E_MODE and settings.ASTRA_E2E_FAKE_FREEIPA_ENABLED


def _require_e2e_fake_freeipa_enabled() -> None:
    if is_e2e_fake_freeipa_enabled():
        return

    raise ImproperlyConfigured(
        "Fake FreeIPA registry requires ASTRA_E2E_MODE=True and ASTRA_E2E_FAKE_FREEIPA_ENABLED=True."
    )


def _normalize_username(username: str) -> str:
    return username.strip().lower()


def _build_e2e_user_registry() -> E2ERegistry:
    def _user(username: str, *, password: str, given_name: str, groups: list[str]) -> dict[str, object]:
        return {
            "password": password,
            "user": {
                "uid": [username],
                "givenname": [given_name],
                "sn": ["User"],
                "displayname": [f"{given_name} User"],
                "cn": [f"{given_name} User"],
                "mail": [f"{username}@example.test"],
                "memberof_group": groups,
                "timezone": ["UTC"],
                "fasIsPrivate": ["FALSE"],
            },
        }

    registry = {
        "regular": _user("regular", password="regular-password", given_name="Regular", groups=["packagers"]),
        "admin": _user(
            "admin", password="admin-password", given_name="Admin", groups=[settings.FREEIPA_ADMIN_GROUP]
        ),
    }
    for index, username in enumerate(E2E_FREEIPA_REGULAR_USERNAMES, start=1):
        registry[username] = _user(username, password="password", given_name=f"Regular {index:02d}", groups=["packagers"])
    return registry


def _new_group(cn: str, *, description: str, members: list[str] | None = None, fas_group: bool = False) -> dict[str, object]:
    return {
        "cn": [cn],
        "description": [description] if description else [],
        "member_user": list(members or []),
        "member_group": [],
        "membermanager_user": [],
        "membermanager_group": [],
        "fasgroup": ["TRUE" if fas_group else "FALSE"],
    }


def _build_e2e_group_registry() -> E2ERegistry:
    admin_group = settings.FREEIPA_ADMIN_GROUP
    return {
        "packagers": _new_group(
            "packagers",
            description="Fake E2E packagers group",
            members=[*E2E_FREEIPA_REGULAR_USERNAMES, "regular"],
        ),
        admin_group: _new_group(admin_group, description="Fake E2E admin group", members=["admin"]),
    }


_E2E_REGISTRY_BUILDERS: dict[E2ERegistryKind, Callable[[], E2ERegistry]] = {
    "users": _build_e2e_user_registry,
    "stageusers": dict,
    "groups": _build_e2e_group_registry,
    "agreements": dict,
}
_E2E_REGISTRY_CACHE_KEYS: dict[E2ERegistryKind, str] = {
    "users": "astra:e2e_freeipa:users",
    "stageusers": "astra:e2e_freeipa:stageusers",
    "groups": "astra:e2e_freeipa:groups",
    "agreements": "astra:e2e_freeipa:agreements",
}
# The cache is the copy shared between the web and management-command processes;
# this dict shadows it so the fake still works with a non-storing cache backend.
_E2E_REGISTRIES: dict[E2ERegistryKind, E2ERegistry] = {}


def load_e2e_registry(kind: E2ERegistryKind) -> E2ERegistry:
    """Return a private copy of a fake directory registry; persist changes with `store_e2e_registry`."""

    if kind not in _E2E_REGISTRIES:
        cached = cache.get(_E2E_REGISTRY_CACHE_KEYS[kind])
        if isinstance(cached, dict):
            _E2E_REGISTRIES[kind] = deepcopy(cached)
        else:
            store_e2e_registry(kind, _E2E_REGISTRY_BUILDERS[kind]())
    return deepcopy(_E2E_REGISTRIES[kind])


def store_e2e_registry(kind: E2ERegistryKind, registry: E2ERegistry) -> None:
    _E2E_REGISTRIES[kind] = deepcopy(registry)
    cache.set(_E2E_REGISTRY_CACHE_KEYS[kind], deepcopy(registry), timeout=None)


@receiver(setting_changed)
def _drop_in_process_registries_on_fake_freeipa_toggle(*, setting: str, **kwargs: object) -> None:
    # Re-read the shared cache whenever override_settings flips the mode, so state
    # left by an earlier test (whose cache rows were rolled back) does not leak in.
    if setting in {"ASTRA_E2E_MODE", "ASTRA_E2E_FAKE_FREEIPA_ENABLED"}:
        _E2E_REGISTRIES.clear()


def reset_e2e_fake_freeipa_state() -> None:
    _require_e2e_fake_freeipa_enabled()

    existing = {kind: tuple(load_e2e_registry(kind)) for kind in _E2E_REGISTRY_BUILDERS}
    _E2E_REGISTRIES.clear()
    for kind, build in _E2E_REGISTRY_BUILDERS.items():
        store_e2e_registry(kind, build())

    # This rewrites the directory behind the app's back, so drop everything it cached.
    for username in {*existing["users"], *existing["stageusers"], *_E2E_REGISTRIES["users"]}:
        invalidate_user_cache(username)
    for group_cn in {*existing["groups"], *_E2E_REGISTRIES["groups"]}:
        invalidate_group_cache(group_cn)
    for agreement_cn in existing["agreements"]:
        invalidate_agreement_cache(agreement_cn)

    invalidate_users_list_cache()
    invalidate_groups_list_cache()
    invalidate_agreements_list_cache()


def _agreement_membership_response() -> dict[str, object]:
    return {
        "completed": 1,
        "failed": {
            "member": {"group": [], "user": []},
            "memberuser": {"user": []},
        },
    }


def _group_membership_response() -> dict[str, object]:
    return {
        "completed": 1,
        "failed": {
            "member": {
                "group": [],
                "user": [],
                "service": [],
                "idoverrideuser": [],
            },
        },
    }


def _set_membership_values(record: dict[str, object], key: str, values: list[str]) -> None:
    cleaned_values = [value for value in values if value]
    if cleaned_values:
        record[key] = cleaned_values
        return
    record.pop(key, None)


def _normalized_rpc_values(value: object) -> list[str]:
    if isinstance(value, str):
        values: list[object] = [value]
    elif isinstance(value, list):
        values = value
    else:
        values = []

    return [str(item).strip() for item in values if str(item).strip()]


def _rpc_target(rpc_args: list[object]) -> str:
    return str(rpc_args[0] if rpc_args else "").strip()


def _registry_user(username: str) -> dict[str, object] | None:
    record = load_e2e_registry("users").get(_normalize_username(username))
    if record is None:
        return None
    return cast(dict[str, object], record["user"])


def _record_attrs(kwargs: dict[str, object]) -> Iterable[tuple[str, object]]:
    """Yield (attribute, value) pairs of a user_mod/stageuser_add call, minus the `o_` prefix."""

    for key, value in kwargs.items():
        yield key.removeprefix("o_"), value


def _as_attr_values(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _as_datetime_attr_values(name: str, value: object) -> list[dict[str, str]]:
    """Convert a DateTime param as FreeIPA does, so a value the server would refuse fails E2E too."""
    for date_format in _DATETIME_ACCEPTED_FORMATS:
        try:
            moment = datetime.datetime.strptime(str(value), date_format).replace(tzinfo=datetime.UTC)
        except ValueError:
            continue
        return [{"__datetime__": moment.strftime(_DATETIME_ACCEPTED_FORMATS[0])}]
    raise exceptions.BadRequest(
        f"invalid '{name}': does not match any of accepted formats: {', '.join(_DATETIME_ACCEPTED_FORMATS)}",
        _FREEIPA_CONVERSION_ERROR_CODE,
    )


class E2EFreeIPAClient:
    """In-memory FreeIPA for E2E runs.

    Like the real server it knows nothing about the app's caches: invalidating
    them after a write is the app layer's job, and the fake must not hide a
    missing invalidation.
    """

    # One in-memory server, so there is no replica to steer a follow-up call to.
    current_host = "e2e-fake-freeipa"

    def change_password(self, username: str, new_password: str, old_password: str, otp: str | None = None) -> None:
        registry = load_e2e_registry("users")
        record = registry.get(_normalize_username(username))
        if record is None or str(record["password"]) != old_password:
            raise exceptions.PWChangeInvalidPassword()
        record["password"] = new_password
        store_e2e_registry("users", registry)

    def _request(self, method: str, args: list[object] | None, params: dict[str, object] | None) -> dict[str, object]:
        rpc_args = args or []
        rpc_params = params or {}

        if method.startswith("fasagreement_"):
            return self._agreement_request(method.removeprefix("fasagreement_"), rpc_args, rpc_params)

        if method in {"group_add_member_manager", "group_remove_member_manager"}:
            group_cn = _rpc_target(rpc_args)
            registry = load_e2e_registry("groups")
            group = registry.get(group_cn)
            if group is None:
                raise exceptions.NotFound("group not found")

            usernames = [_normalize_username(value) for value in _normalized_rpc_values(rpc_params.get("user"))]
            sponsors = list(cast(list[str], group.get("membermanager_user", [])))
            if method == "group_add_member_manager":
                user_registry = load_e2e_registry("users")
                for username in usernames:
                    if username not in user_registry:
                        raise exceptions.NotFound("user not found")
                    if username not in {_normalize_username(value) for value in sponsors}:
                        sponsors.append(username)
            else:
                sponsors = [value for value in sponsors if _normalize_username(value) not in usernames]

            _set_membership_values(group, "membermanager_user", sponsors)
            store_e2e_registry("groups", registry)
            return _group_membership_response()

        raise exceptions.BadRequest(f"unsupported e2e fake FreeIPA method: {method}")

    def _agreement_request(self, action: str, rpc_args: list[object], rpc_params: dict[str, object]) -> dict[str, object]:
        registry = load_e2e_registry("agreements")

        if action == "find":
            agreements = list(registry.values())
            return {"count": len(agreements), "result": agreements}

        cn = _rpc_target(rpc_args)
        description = normalize_str(rpc_params.get("description"))

        if action == "add":
            agreement: dict[str, object] = {
                "cn": [cn],
                "description": [description] if description else [],
                "ipaenabledflag": ["TRUE"],
            }
            registry[cn] = agreement
            store_e2e_registry("agreements", registry)
            return {"result": agreement}

        if action == "del":
            registry.pop(cn, None)
            store_e2e_registry("agreements", registry)
            return {"result": {}}

        found = registry.get(cn)
        if found is None:
            raise exceptions.BadRequest("agreement not found")
        agreement = found

        if action == "show":
            return {"result": agreement}

        if action == "mod":
            agreement["description"] = [description] if description else []
        elif action in {"enable", "disable"}:
            agreement["ipaenabledflag"] = ["TRUE" if action == "enable" else "FALSE"]
        elif action in {"add_group", "remove_group"}:
            group_cn = normalize_str(rpc_params.get("group"))
            groups = [value for value in cast(list[str], agreement.get("member_group", [])) if value != group_cn]
            if action == "add_group":
                groups.append(group_cn)
            _set_membership_values(agreement, "member_group", groups)
        elif action in {"add_user", "remove_user"}:
            username = _normalize_username(str(rpc_params.get("user") or ""))
            users = [
                value
                for value in cast(list[str], agreement.get("memberuser_user", []))
                if _normalize_username(value) != username
            ]
            if action == "add_user":
                users.append(username)
            _set_membership_values(agreement, "memberuser_user", users)
        else:
            raise exceptions.BadRequest(f"unsupported e2e fake FreeIPA method: fasagreement_{action}")

        store_e2e_registry("agreements", registry)
        if action in {"mod", "enable", "disable"}:
            return {"result": agreement}
        return _agreement_membership_response()

    def user_mod(self, username: str, **kwargs: object) -> dict[str, object]:
        target_username = _normalize_username(username)
        registry = load_e2e_registry("users")
        record = registry.get(target_username)
        if record is None:
            raise exceptions.BadRequest("user not found")

        user = cast(dict[str, object], record["user"])
        for attr_name, value in _record_attrs(kwargs):
            if attr_name == "userpassword":
                record["password"] = str(value)
            elif _is_blank(value):
                user.pop(attr_name, None)
            else:
                user[attr_name] = _as_attr_values(value)

        store_e2e_registry("users", registry)
        return {"result": user}

    def stageuser_add(self, username: str, **kwargs: object) -> dict[str, object]:
        target_username = _normalize_username(username)
        registry = load_e2e_registry("stageusers")
        stageuser: dict[str, object] = {"uid": [target_username]}
        for attr_name, value in _record_attrs(kwargs):
            if attr_name in _DATETIME_ATTRS:
                stageuser[attr_name] = _as_datetime_attr_values(attr_name, value)
            elif not _is_blank(value):
                stageuser[attr_name] = _as_attr_values(value)

        registry[target_username] = stageuser
        store_e2e_registry("stageusers", registry)
        return {"result": stageuser}

    def stageuser_show(self, username: str, **kwargs: object) -> dict[str, object]:
        stageuser = load_e2e_registry("stageusers").get(_normalize_username(username))
        if stageuser is None:
            raise exceptions.NotFound("stage user not found")
        return {"result": stageuser}

    def stageuser_mod(self, username: str, **kwargs: object) -> dict[str, object]:
        registry = load_e2e_registry("stageusers")
        stageuser = registry.get(_normalize_username(username))
        if stageuser is None:
            raise exceptions.NotFound("stage user not found")
        for attr_name, value in _record_attrs(kwargs):
            stageuser[attr_name] = _as_attr_values(value)
        store_e2e_registry("stageusers", registry)
        return {"result": stageuser}

    def stageuser_activate(self, username: str, **kwargs: object) -> dict[str, object]:
        target_username = _normalize_username(username)
        registry = load_e2e_registry("stageusers")
        stageuser = registry.pop(target_username, None)
        if stageuser is None:
            raise exceptions.NotFound("stage user not found")

        user_registry = load_e2e_registry("users")
        user_registry[target_username] = {"password": "", "user": stageuser}
        store_e2e_registry("users", user_registry)
        store_e2e_registry("stageusers", registry)
        return {"result": stageuser}

    def group_add(self, cn: str, **kwargs: object) -> dict[str, object]:
        registry = load_e2e_registry("groups")
        group_cn = cn.strip()
        group = _new_group(
            group_cn,
            description=normalize_str(kwargs.get("o_description")),
            fas_group=bool(kwargs.get("fasgroup")),
        )
        registry[group_cn] = group
        store_e2e_registry("groups", registry)
        return {"result": group}

    def group_show(self, cn: str, **kwargs: object) -> dict[str, object]:
        group = load_e2e_registry("groups").get(cn.strip())
        if group is None:
            raise exceptions.NotFound("group not found")
        return {"result": group}

    def group_find(self, **kwargs: object) -> dict[str, object]:
        group_cn = normalize_str(kwargs.get("o_cn")).lower()
        groups = load_e2e_registry("groups")
        if group_cn:
            matches = [group for name, group in groups.items() if name.lower() == group_cn]
            return {"count": len(matches), "result": matches}
        return {"count": len(groups), "result": list(groups.values())}

    def _change_group_members(self, cn: str, usernames: object, *, add: bool) -> dict[str, object]:
        group_cn = cn.strip()
        registry = load_e2e_registry("groups")
        group = registry.get(group_cn)
        if group is None:
            raise exceptions.NotFound("group not found")

        targets = [_normalize_username(value) for value in _normalized_rpc_values(usernames)]
        user_registry = load_e2e_registry("users")
        if add and any(username not in user_registry for username in targets):
            raise exceptions.NotFound("user not found")

        members = [value for value in cast(list[str], group.get("member_user", [])) if _normalize_username(value) not in targets]
        if add:
            members.extend(targets)
        group["member_user"] = members

        for username in targets:
            record = user_registry.get(username)
            if record is None:
                continue
            user = cast(dict[str, object], record["user"])
            groups = [value for value in cast(list[str], user.get("memberof_group", [])) if value != group_cn]
            if add:
                groups.append(group_cn)
            user["memberof_group"] = groups

        store_e2e_registry("groups", registry)
        store_e2e_registry("users", user_registry)
        return _group_membership_response()

    def group_add_member(self, cn: str, **kwargs: object) -> dict[str, object]:
        return self._change_group_members(cn, kwargs.get("o_user"), add=True)

    def group_remove_member(self, cn: str, **kwargs: object) -> dict[str, object]:
        return self._change_group_members(cn, kwargs.get("o_user"), add=False)

    def user_show(self, username: str, **kwargs: object) -> dict[str, object]:
        user = _registry_user(username)
        if user is None:
            # Real FreeIPA answers a missing user with NotFound; FreeIPAUser.get relies on that to tell it from a failure.
            raise exceptions.NotFound("user not found")
        return {"result": user}

    def user_find(self, **kwargs: object) -> dict[str, object]:
        users = [cast(dict[str, object], entry["user"]) for entry in load_e2e_registry("users").values()]

        username = _normalize_username(str(kwargs.get("o_uid") or ""))
        if username:
            matches = [user for user in users if user["uid"] == [username]]
            return {"count": len(matches), "result": matches}

        email = normalize_str(kwargs.get("o_mail")).lower()
        if email:
            matches = [user for user in users if email in {value.lower() for value in cast(list[str], user["mail"])}]
            return {"count": len(matches), "result": matches}

        criteria = _normalize_username(str(kwargs.get("a_criteria") or ""))
        if criteria:
            limit = int(str(kwargs.get("o_sizelimit") or 0))
            matches = []
            for user in users:
                searchable = (
                    str(item).strip().lower()
                    for key in ("uid", "displayname", "cn", "givenname", "sn", "mail")
                    for item in _normalized_rpc_values(user.get(key))
                )
                if any(criteria in value for value in searchable):
                    matches.append(user)
                    if 0 < limit <= len(matches):
                        break
            return {"count": len(matches), "result": matches}

        return {"count": len(users), "result": users}


def get_e2e_auth_client(*, username: str, password: str) -> ClientMeta:
    _require_e2e_fake_freeipa_enabled()
    record = load_e2e_registry("users").get(_normalize_username(username))
    if record is None or str(record["password"]) != str(password):
        raise exceptions.InvalidSessionPassword()
    return cast(ClientMeta, E2EFreeIPAClient())


def get_e2e_service_client() -> ClientMeta:
    _require_e2e_fake_freeipa_enabled()
    return cast(ClientMeta, E2EFreeIPAClient())


def seed_e2e_user(username: str, **attrs: object) -> None:
    """Write user attributes straight into the fake directory for E2E seeding.

    Seed commands bypass the app layer, so they drop the app's caches here
    rather than relying on the fake to do it.
    """

    get_e2e_service_client().user_mod(username, **attrs)
    invalidate_user_cache(_normalize_username(username))
    invalidate_users_list_cache()


def add_e2e_users(usernames: Iterable[str]) -> None:
    """Register bare accounts for people that seeded records name, so links to their profiles resolve.

    Accounts that exist already are left as they are.
    """
    usernames = [_normalize_username(username) for username in usernames]
    registry = load_e2e_registry("users")
    for username in usernames:
        registry.setdefault(
            username,
            {
                "password": "password",
                "user": {
                    "uid": [username],
                    "mail": [f"{username}@example.test"],
                    "memberof_group": [],
                    "timezone": ["UTC"],
                    "fasIsPrivate": ["FALSE"],
                },
            },
        )
    store_e2e_registry("users", registry)
    for username in usernames:
        invalidate_user_cache(username)
    invalidate_users_list_cache()


def ensure_e2e_actors(usernames: Iterable[str], *, country: str = "US", sign_coc: bool = True) -> None:
    """Prepare E2E actors for self-service: declare their country and, unless told not to,
    sign the Code of Conduct, which membership actions require."""
    # Imported here: core.freeipa.agreement imports core.freeipa.client, which imports this module.
    from core.freeipa.agreement import FreeIPAFASAgreement

    usernames = list(usernames)
    for username in usernames:
        seed_e2e_user(username, **{settings.SELF_SERVICE_ADDRESS_COUNTRY_ATTR: country})

    if not sign_coc:
        return
    agreement_cn = settings.COMMUNITY_CODE_OF_CONDUCT_AGREEMENT_CN
    agreement = FreeIPAFASAgreement.get(agreement_cn) or FreeIPAFASAgreement.create(agreement_cn, description="CoC")
    for username in usernames:
        if username not in agreement.users:
            agreement.add_user(username)


__all__ = [
    "E2E_FREEIPA_USERNAMES",
    "add_e2e_users",
    "ensure_e2e_actors",
    "get_e2e_auth_client",
    "get_e2e_service_client",
    "is_e2e_fake_freeipa_enabled",
    "load_e2e_registry",
    "reset_e2e_fake_freeipa_state",
    "seed_e2e_user",
    "store_e2e_registry",
]
