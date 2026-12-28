"""A stand-in for the python-freeipa service client, so the real wrapper code runs in a test.

It keeps users and groups, records every write, and answers the way FreeIPA does: a refused member
change comes back in the `failed` payload, a missing entry raises `NotFound`.
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from unittest.mock import patch

from django.core.cache import cache
from python_freeipa import exceptions

from core.cache_tools import state_cache


class FakeFreeIPAClient:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, object]] = {}
        self.groups: dict[str, dict[str, object]] = {}
        self.agreements: dict[str, dict[str, object]] = {}
        self.otp_tokens: dict[str, list[object]] = {}
        # Writes FreeIPA was asked for, as (command, entry name, options).
        self.writes: list[tuple[str, str, dict[str, object]]] = []
        # What goes wrong, keyed by (command, name). The name is the member for member changes and the
        # entry otherwise; "*" matches any. An exception is raised; a string is the refusal reason in `failed`.
        self.failures: dict[tuple[str, str], Exception | str] = {}

    def add_user(self, username: str, **attrs: object) -> None:
        self.users[username] = {"uid": [username], **attrs}

    def add_group(
        self,
        cn: str,
        *,
        members: Iterable[str] = (),
        member_groups: Iterable[str] = (),
        sponsors: Iterable[str] = (),
        sponsor_groups: Iterable[str] = (),
        **attrs: object,
    ) -> None:
        self.groups[cn] = {
            "cn": [cn],
            "member_user": list(members),
            "member_group": list(member_groups),
            "membermanager_user": list(sponsors),
            "membermanager_group": list(sponsor_groups),
            **attrs,
        }

    def written(self) -> list[tuple[str, str]]:
        return [(command, name) for command, name, _options in self.writes]

    def _check(self, command: str, name: str) -> str | None:
        failure = self.failures.get((command, name), self.failures.get((command, "*")))
        if isinstance(failure, Exception):
            raise failure
        return failure

    def _group(self, cn: str) -> dict[str, object]:
        if cn not in self.groups:
            raise exceptions.NotFound(message=f"{cn}: group not found", code=4001)
        return self.groups[cn]

    def _user_row(self, username: str) -> dict[str, object]:
        memberof = [cn for cn, group in self.groups.items() if username in group["member_user"]]
        return {**self.users[username], "memberof_group": memberof}

    def user_show(self, username: str, **_options: object) -> dict[str, object]:
        self._check("user_show", username)
        if username not in self.users:
            raise exceptions.NotFound(message=f"{username}: user not found", code=4001)
        return {"result": self._user_row(username)}

    def user_find(self, o_uid: str | None = None, **_options: object) -> dict[str, object]:
        self._check("user_find", o_uid or "*")
        rows = [self._user_row(name) for name in self.users if o_uid is None or name == o_uid]
        return {"count": len(rows), "result": rows}

    def user_add(self, username: str, givenname: str, sn: str, cn: str, **options: object) -> dict[str, object]:
        self.writes.append(("user_add", username, options))
        self._check("user_add", username)
        self.add_user(username, givenname=[givenname], sn=[sn], cn=[cn])
        if "o_mail" in options:
            self.users[username]["mail"] = [options["o_mail"]]
        return {"result": self._user_row(username)}

    def user_mod(self, username: str, **options: object) -> dict[str, object]:
        self.writes.append(("user_mod", username, options))
        self._check("user_mod", username)
        return {"result": self._user_row(username)}

    def user_del(self, username: str) -> dict[str, object]:
        self.writes.append(("user_del", username, {}))
        self._check("user_del", username)
        if username not in self.users:
            raise exceptions.NotFound(message=f"{username}: user not found", code=4001)
        del self.users[username]
        return {"result": {"failed": []}}

    def otptoken_find(self, o_ipatokenowner: str, **_options: object) -> dict[str, object]:
        self._check("otptoken_find", o_ipatokenowner)
        rows = self.otp_tokens.get(o_ipatokenowner, [])
        return {"count": len(rows), "result": rows}

    def otptoken_mod(self, a_ipatokenuniqueid: str, **options: object) -> dict[str, object]:
        self.writes.append(("otptoken_mod", a_ipatokenuniqueid, options))
        self._check("otptoken_mod", a_ipatokenuniqueid)
        return {"result": {}}

    def group_find(self, o_cn: str | None = None, **_options: object) -> dict[str, object]:
        self._check("group_find", o_cn or "*")
        rows = [dict(group) for cn, group in self.groups.items() if o_cn is None or cn == o_cn]
        return {"count": len(rows), "result": rows}

    def _change_members(
        self, command: str, cn: str, *, add: bool, attr_prefix: str, names_by_kind: dict[str, list[str]]
    ) -> dict[str, object]:
        group = self._group(cn)
        failed: dict[str, list[list[str]]] = {"user": [], "group": []}
        completed = 0
        for kind, names in names_by_kind.items():
            for name in names:
                self.writes.append((command, cn, {kind: name}))
                reason = self._check(command, name)
                if reason is not None:
                    failed[kind].append([name, reason])
                    continue
                current: list[str] = group[f"{attr_prefix}_{kind}"]
                if add:
                    current.append(name)
                else:
                    current.remove(name)
                completed += 1
        bucket = "member" if attr_prefix == "member" else "membermanager"
        return {"result": dict(group), "completed": completed, "failed": {bucket: failed}}

    def group_add_member(self, cn: str, o_user: list[str] | None = None, o_group: list[str] | None = None):
        return self._change_members(
            "group_add_member",
            cn,
            add=True,
            attr_prefix="member",
            names_by_kind={"user": o_user or [], "group": o_group or []},
        )

    def group_remove_member(self, cn: str, o_user: list[str] | None = None, o_group: list[str] | None = None):
        return self._change_members(
            "group_remove_member",
            cn,
            add=False,
            attr_prefix="member",
            names_by_kind={"user": o_user or [], "group": o_group or []},
        )

    def add_agreement(
        self, cn: str, *, users: Iterable[str] = (), groups: Iterable[str] = (), enabled: bool = True
    ) -> None:
        self.agreements[cn] = {
            "cn": [cn],
            "description": [""],
            "ipaenabledflag": ["TRUE" if enabled else "FALSE"],
            "memberuser_user": list(users),
            "member_group": list(groups),
        }

    def _request(self, method: str, args: list[str], params: dict[str, object]):
        if method in {"group_add_member_manager", "group_remove_member_manager"}:
            return self._change_members(
                method,
                args[0],
                add=method == "group_add_member_manager",
                attr_prefix="membermanager",
                names_by_kind=params,
            )
        if method == "fasagreement_find":
            self._check(method, "*")
            return {"count": len(self.agreements), "result": [dict(row) for row in self.agreements.values()]}
        if method.startswith("fasagreement_"):
            return self._fasagreement(method, args[0], params)
        raise AssertionError(f"FakeFreeIPAClient does not know {method}")

    def _fasagreement(self, method: str, cn: str, params: dict[str, object]) -> dict[str, object]:
        verb = method.removeprefix("fasagreement_")
        if verb != "show":
            self.writes.append((method, cn, params))
        # Member changes fail by member name, as for groups.
        member = params.get("user") or params.get("group")
        reason = self._check(method, str(member or cn))
        if verb == "add":
            self.add_agreement(cn)
            self.agreements[cn]["description"] = [params.get("description", "")]
            return {"result": dict(self.agreements[cn])}
        if cn not in self.agreements:
            raise exceptions.NotFound(message=f"{cn}: User Agreement not found", code=4001)
        row = self.agreements[cn]
        if verb == "del":
            if row["memberuser_user"] or row["member_group"]:
                raise exceptions.Denied(message="Not allowed to delete User Agreement with linked groups", code=2100)
            del self.agreements[cn]
        elif verb == "mod":
            row["description"] = [params["description"]]
        elif verb in {"enable", "disable"}:
            row["ipaenabledflag"] = ["TRUE" if verb == "enable" else "FALSE"]
        elif member:
            attr, bucket = ("memberuser_user", "memberuser") if "user" in params else ("member_group", "member")
            kind = "user" if "user" in params else "group"
            if reason is not None:
                return {"result": dict(row), "completed": 0, "failed": {bucket: {kind: [[member, reason]]}}}
            if verb.startswith("add_"):
                row[attr].append(member)
            else:
                row[attr].remove(member)
            return {"result": dict(row), "completed": 1, "failed": {bucket: {kind: []}}}
        return {"result": dict(row)}

    def group_add(self, cn: str, **options: object) -> dict[str, object]:
        self.writes.append(("group_add", cn, options))
        self._check("group_add", cn)
        self.add_group(cn)
        return {"result": dict(self.groups[cn])}

    def group_mod(self, cn: str, **options: object) -> dict[str, object]:
        self.writes.append(("group_mod", cn, options))
        self._check("group_mod", cn)
        return {"result": dict(self._group(cn))}

    def group_del(self, cn: str) -> dict[str, object]:
        self.writes.append(("group_del", cn, {}))
        self._check("group_del", cn)
        self._group(cn)
        del self.groups[cn]
        return {"result": {"failed": []}}


@contextmanager
def fake_freeipa_client() -> Iterator[FakeFreeIPAClient]:
    """Serve every service-account call from one fake client, with nothing cached from before."""
    client = FakeFreeIPAClient()
    cache.clear()
    state_cache.clear()
    with patch("core.freeipa.user._get_freeipa_service_client_cached", return_value=client):
        try:
            yield client
        finally:
            cache.clear()
            state_cache.clear()
