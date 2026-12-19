from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal

from django.core.cache import cache
from python_freeipa import ClientMeta, exceptions

from core.cache_tools import state_cache
from core.freeipa.circuit_breaker import _is_freeipa_availability_error
from core.freeipa.client import _with_freeipa_service_client_retry
from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.user import _FreeIPAClientMixin
from core.freeipa.utils import (
    _agreement_cache_key,
    _agreements_list_cache_key,
    _clean_str_list,
    _invalidate_agreement_cache,
    _invalidate_agreements_list_cache,
)
from core.ipa_utils import bool_from_ipa
from core.logging_extras import current_exception_log_fields

logger = logging.getLogger("core.backends")

# Cached in place of an agreement FreeIPA doesn't have, so repeated lookups of a made-up cn cost
# one cache read. Short, since `create` is the only invalidation for a miss.
_MISSING = "__missing__"
_MISSING_CACHE_SECONDS = 60


class FreeIPAFASAgreement(_FreeIPAClientMixin):
    """A non-persistent User Agreement object backed by FreeIPA.

    This relies on the freeipa-fas plugin, which exposes the fasagreement
    family of commands (fasagreement-find/show/add/mod/del/enable/disable,
    and membership operations).
    """

    def __init__(self, cn: str, agreement_data: dict[str, object] | None = None):
        self.cn = cn.strip()
        self._agreement_data: dict[str, object] = agreement_data or {}

        description = self._agreement_data.get("description", "")
        if isinstance(description, list):
            description = description[0] if description else ""
        self.description: str = str(description).strip() if description else ""

        enabled_raw = self._agreement_data.get("ipaenabledflag", None)
        if isinstance(enabled_raw, list):
            enabled_raw = enabled_raw[0] if enabled_raw else None
        self.enabled = bool_from_ipa(enabled_raw, default=True)

        self.groups = self._multi_value_first_present(
            self._agreement_data,
            keys=("member_group", "member", "membergroup"),
        )
        # Lowercased like FreeIPA usernames, so callers can test `username in agreement.users`.
        self.users = [
            user.lower()
            for user in self._multi_value_first_present(
                self._agreement_data,
                keys=("memberuser_user", "memberuser", "member_user"),
            )
        ]

    @staticmethod
    def _multi_value_first_present(source: dict[str, object], *, keys: tuple[str, ...]) -> list[str]:
        for key in keys:
            value = source.get(key, None)
            if value is None:
                continue
            cleaned = _clean_str_list(value)
            if cleaned:
                return cleaned
        return []

    def __str__(self) -> str:
        return self.cn

    @classmethod
    def all(cls) -> list[FreeIPAFASAgreement]:
        cache_key = _agreements_list_cache_key()
        cached = cache.get(cache_key)
        if cached is not None:
            agreements = cached or []
        else:
            try:
                result = _with_freeipa_service_client_retry(
                    cls.get_client,
                    lambda client: cls._rpc(
                        client,
                        "fasagreement_find",
                        [],
                        {"all": True, "sizelimit": 0, "timelimit": 0},
                    ),
                )
                agreements = (result or {}).get("result", []) if isinstance(result, dict) else []
                cache.set(cache_key, agreements)
                # Never expires and survives invalidation and culls (hence the state cache), so an
                # outage right after someone signs doesn't make every user look unsigned.
                state_cache.set(f"{cache_key}:last_known", agreements, timeout=None)
            except Exception as e:
                logger.exception(
                    f"Failed to list FAS agreements: {e}",
                    extra=current_exception_log_fields(),
                )
                if not _is_freeipa_availability_error(e):
                    return []
                # Callers gate actions on this list; an outage must not read as "no agreements".
                agreements = state_cache.get(f"{cache_key}:last_known")
                if agreements is None:
                    raise

        items: list[FreeIPAFASAgreement] = []
        for a in agreements:
            if not isinstance(a, dict):
                continue
            cn = a.get("cn")
            if isinstance(cn, list):
                cn = cn[0] if cn else None
            if not cn:
                continue
            items.append(cls(str(cn), a))
        return items

    @classmethod
    def get(cls, cn: str, *, before_fetch: Callable[[], None] | None = None) -> FreeIPAFASAgreement | None:
        """The agreement, or None if FreeIPA has none (or the lookup failed).

        `before_fetch` runs only when FreeIPA is about to be called, so callers can charge a
        budget for real lookups and not for cache hits. An exception it raises propagates.
        """
        cache_key = _agreement_cache_key(cn)
        cached = cache.get(cache_key)
        if cached == _MISSING:
            return None
        if cached is not None:
            return cls(cn, cached)

        if before_fetch is not None:
            before_fetch()

        def show(client: ClientMeta) -> object:
            # Unknown cns are routine on the public agreement page, not an error to log or retry.
            try:
                return cls._rpc(client, "fasagreement_show", [cn], {"all": True})
            except exceptions.NotFound:
                return _MISSING

        try:
            result = _with_freeipa_service_client_retry(cls.get_client, show)
            if result == _MISSING:
                cache.set(cache_key, _MISSING, timeout=_MISSING_CACHE_SECONDS)
                return None
            if isinstance(result, dict) and isinstance(result.get("result"), dict):
                data = result["result"]
                cache.set(cache_key, data)
                return cls(cn, data)
        except Exception as e:
            logger.exception(
                f"Failed to get FAS agreement cn={cn}: {e}",
                extra=current_exception_log_fields(),
            )
        return None

    @classmethod
    def create(cls, cn: str, *, description: str | None = None) -> FreeIPAFASAgreement:
        desc = description.strip() if description else ""
        try:
            params: dict[str, object] = {}
            if desc:
                params["description"] = desc
            _with_freeipa_service_client_retry(
                cls.get_client,
                lambda client: cls._rpc(
                    client,
                    "fasagreement_add",
                    [cn],
                    params,
                ),
            )
            _invalidate_agreements_list_cache()
            # A lookup before the add may have cached the cn as missing.
            _invalidate_agreement_cache(cn)
            return cls.get(cn) or cls(cn, {"cn": [cn], "description": [desc], "ipaenabledflag": ["TRUE"]})
        except Exception:
            logger.exception(
                "Failed to create FAS agreement cn=%s",
                cn,
                extra=current_exception_log_fields(),
            )
            raise

    def set_description(self, description: str | None) -> None:
        desc = description.strip() if description else ""
        try:
            _with_freeipa_service_client_retry(
                self.get_client,
                lambda client: self._rpc(
                    client,
                    "fasagreement_mod",
                    [self.cn],
                    {"description": desc},
                ),
            )
            _invalidate_agreement_cache(self.cn)
            _invalidate_agreements_list_cache()
            self.description = desc
        except Exception:
            logger.exception(
                "Failed to modify FAS agreement description cn=%s",
                self.cn,
                extra=current_exception_log_fields(),
            )
            raise

    def set_enabled(self, enabled: bool) -> None:
        try:
            if enabled:
                _with_freeipa_service_client_retry(
                    self.get_client,
                    lambda client: self._rpc(client, "fasagreement_enable", [self.cn], {}),
                )
            else:
                _with_freeipa_service_client_retry(
                    self.get_client,
                    lambda client: self._rpc(client, "fasagreement_disable", [self.cn], {}),
                )
            _invalidate_agreement_cache(self.cn)
            _invalidate_agreements_list_cache()
            self.enabled = bool(enabled)
        except Exception:
            logger.exception(
                "Failed to set FAS agreement enabled cn=%s enabled=%s",
                self.cn,
                enabled,
                extra=current_exception_log_fields(),
            )
            raise

    def _change_membership(self, *, add: bool, kind: Literal["user", "group"], name: str) -> None:
        """Link a user or group to this agreement (or unlink it) and confirm FreeIPA applied it."""

        # freeipa-fas names the member option after the member type, singular.
        action = f"fasagreement_{'add' if add else 'remove'}_{kind}"
        self._mutate(
            lambda client: self._rpc(client, action, [self.cn], {kind: name}),
            action=action,
            subject=f"agreement={self.cn} {kind}={name}",
        )
        _invalidate_agreement_cache(self.cn)
        _invalidate_agreements_list_cache()

        fresh = type(self).get(self.cn)
        if fresh is None:
            linked = False
        elif kind == "user":
            linked = name.strip().lower() in fresh.users
        else:
            linked = name in fresh.groups
        # A missing agreement only contradicts an add: nothing is linked to it.
        if linked != add and (fresh is not None or add):
            message = f"FreeIPA {action} did not persist (agreement={self.cn} {kind}={name})"
            logger.error(message)
            raise FreeIPAOperationFailed(message)

        if fresh is not None:
            self.groups = list(fresh.groups)
            self.users = list(fresh.users)

    def add_group(self, group_cn: str) -> None:
        self._change_membership(add=True, kind="group", name=group_cn)

    def remove_group(self, group_cn: str) -> None:
        self._change_membership(add=False, kind="group", name=group_cn)

    def add_user(self, username: str) -> None:
        self._change_membership(add=True, kind="user", name=username)

    def remove_user(self, username: str) -> None:
        self._change_membership(add=False, kind="user", name=username)

    def delete(self) -> None:
        try:
            _with_freeipa_service_client_retry(
                self.get_client,
                lambda client: self._rpc(client, "fasagreement_del", [self.cn], {}),
            )
            _invalidate_agreement_cache(self.cn)
            _invalidate_agreements_list_cache()
        except exceptions.Denied as e:
            msg = str(e)
            if "Not allowed to delete User Agreement with linked groups" not in msg:
                logger.exception(
                    "Failed to delete FAS agreement cn=%s",
                    self.cn,
                    extra=current_exception_log_fields(),
                )
                raise

            logger.info(
                "FreeIPA denied deletion of agreement cn=%s due to linked members; unlinking and retrying",
                self.cn,
            )

            _invalidate_agreement_cache(self.cn)
            fresh = self.get(self.cn) or self
            for group_cn in list(fresh.groups):
                fresh.remove_group(group_cn)
            for username in list(fresh.users):
                fresh.remove_user(username)

            _with_freeipa_service_client_retry(
                self.get_client,
                lambda client: self._rpc(client, "fasagreement_del", [self.cn], {}),
            )
            _invalidate_agreement_cache(self.cn)
            _invalidate_agreements_list_cache()
        except Exception:
            logger.exception(
                "Failed to delete FAS agreement cn=%s",
                self.cn,
                extra=current_exception_log_fields(),
            )
            raise


__all__ = ["FreeIPAFASAgreement"]
