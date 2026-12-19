import logging
from collections.abc import Callable, Collection
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.db import connection
from django.utils.crypto import salted_hmac
from python_freeipa import ClientMeta, exceptions

from core.freeipa.client import (
    _get_current_viewer_username,
    _get_freeipa_service_client_cached,
    _with_freeipa_service_client_retry,
    clear_current_viewer_username,
    set_current_viewer_username,
)
from core.freeipa.exceptions import FreeIPAOperationFailed
from core.freeipa.utils import (
    _clean_str_list,
    _directory_user_rows,
    _first_attr_ci,
    _invalidate_user_cache,
    _invalidate_users_list_cache,
    _raise_if_freeipa_failed,
    _session_user_id_for_username,
    _user_cache_key,
    _username_from_row,
    _users_list_cache_key,
    normalize_freeipa_name,
)
from core.ipa_utils import bool_from_ipa
from core.logging_extras import current_exception_log_fields

logger = logging.getLogger("core.backends")

_LIGHTWEIGHT_LOOKUP_SERIAL_THRESHOLD = 2
_LIGHTWEIGHT_LOOKUP_CHUNK_SIZE = 2
_LIGHTWEIGHT_LOOKUP_MAX_WORKERS = 4


class _FreeIPAPK:
    attname = 'username'
    name = 'username'

    def value_to_string(self, obj: FreeIPAUser | DegradedFreeIPAUser) -> str:
        return str(_session_user_id_for_username(obj.username))


class _FreeIPAMeta:
    pk = _FreeIPAPK()


class DegradedFreeIPAUser:
    def __init__(self, username: str) -> None:
        self.username = str(username).strip() if username else ""
        self.backend = "core.freeipa.auth_backend.FreeIPAAuthBackend"
        self._meta = _FreeIPAMeta()
        self.is_authenticated = True
        self.is_anonymous = False
        self.is_staff = False
        self.is_superuser = False
        self.email = ""
        self.first_name = ""
        self.last_name = ""
        self.displayname = ""
        self.commonname = ""
        self.gecos = ""
        self.fasstatusnote = ""
        self.groups_list: list[str] = []
        self.timezone: str | None = None
        self.last_login = None

    def get_username(self) -> str:
        return self.username

    @property
    def full_name(self) -> str:
        return self.displayname or self.username

    def get_full_name(self) -> str:
        return self.full_name

    def get_short_name(self) -> str:
        return self.first_name or self.username

    def get_session_auth_hash(self) -> str:
        return salted_hmac('freeipa-user', self.username, secret=settings.SECRET_KEY).hexdigest()

    def get_all_permissions(self, obj: object | None = None) -> set[str]:
        return set()

    def has_perm(self, perm: str, obj: object | None = None) -> bool:
        return False

    def has_perms(self, perm_list: list[str], obj: object | None = None) -> bool:
        return False


class FreeIPAManager:
    """
    A mock manager to mimic Django's RelatedManager.
    """

    def __init__(self, iterable):
        self._iterable = iterable

    def all(self):
        return self._iterable

    def count(self):
        return len(self._iterable)

    def __iter__(self):
        return iter(self._iterable)


def _derived_name_attrs(first_name: str, last_name: str, username: str) -> dict[str, str]:
    """user_mod options for the name fields FreeIPA keeps in sync with givenname/sn."""

    first = first_name.strip()
    last = last_name.strip()
    name = f"{first} {last}".strip() or username
    attrs = {"o_cn": name, "o_gecos": name, "o_displayname": name}
    initials = f"{first[:1]}{last[:1]}".upper()
    if initials:
        attrs["o_initials"] = initials
    return attrs


class _FreeIPAClientMixin:
    """Shared service-client helpers for FreeIPA-backed model classes."""

    @classmethod
    def get_client(cls) -> ClientMeta:
        """Return a FreeIPA client authenticated as the service account."""
        return _get_freeipa_service_client_cached()

    @classmethod
    def _mutate(cls, fn: Callable[[ClientMeta], object], *, action: str, subject: str) -> object:
        """Run a FreeIPA write through the retry wrapper, failing on structured errors.

        Membership commands report per-member failures in a `failed` payload
        instead of raising; checking it inside the wrapper means it logs those
        once, like any other RPC error.
        """

        def _call(client: ClientMeta) -> object:
            result = fn(client)
            _raise_if_freeipa_failed(result, action=action, subject=subject)
            return result

        return _with_freeipa_service_client_retry(cls.get_client, _call)

    @classmethod
    def _rpc(cls, client: ClientMeta, method: str, args: list[object] | None, params: dict[str, object] | None):
        """Call a FreeIPA JSON-RPC method.

        python-freeipa's ClientMeta doesn't generate methods for custom plugin
        commands (e.g. fasagreement_*). All clients expose a raw `_request()`
        method which can call any command the server supports.
        """
        # hasattr needed: duck-typing check against third-party ClientMeta
        if not hasattr(client, "_request"):
            raise FreeIPAOperationFailed("FreeIPA client does not support raw JSON-RPC requests")
        return client._request(method, args or [], params or {})


class FreeIPAUser(_FreeIPAClientMixin):
    """
    A non-persistent user object backed by FreeIPA.
    """

    def __init__(self, username, user_data=None, *, respect_privacy: bool = True):
        self.username = str(username).strip() if username else ""
        self.backend = "core.freeipa.auth_backend.FreeIPAAuthBackend"
        self._user_data = dict(user_data) if isinstance(user_data, dict) else {}
        self.is_authenticated = True
        self.is_anonymous = False
        self._meta = _FreeIPAMeta()
        self._permission_cache: set[str] | None = None

        self.last_login = None

        def _first(key: str) -> str:
            value = _first_attr_ci(self._user_data, key)
            return str(value).strip() if value else ""

        self.first_name = _first("givenname")
        self.last_name = _first("sn")
        self.commonname = _first("cn")
        self.displayname = _first("displayname")
        self.gecos = _first("gecos")
        self.email = _first("mail")
        self.last_password_change = _first("krbLastPwdChange")
        self.fasstatusnote = _first("fasstatusnote")
        # None when unset, so callers fall back to their default zone.
        self.timezone: str | None = _first("fasTimezone") or None
        self.fas_is_private = bool_from_ipa(_first_attr_ci(self._user_data, "fasIsPrivate"), default=False)
        self.is_active = not bool_from_ipa(_first_attr_ci(self._user_data, "nsaccountlock"), default=False)

        self.direct_groups_list = _clean_str_list(self._user_data.get("memberof_group", []))
        self.indirect_groups_list = _clean_str_list(self._user_data.get("memberofindirect_group", []))
        self.groups_list = _clean_str_list(self.direct_groups_list + self.indirect_groups_list)

        admin_group = settings.FREEIPA_ADMIN_GROUP
        self.is_staff = admin_group in self.groups_list
        self.is_superuser = admin_group in self.groups_list

        # Fail closed: with no viewer (anonymous request, background job) a private user is
        # redacted too. Callers that need the real record pass respect_privacy=False.
        viewer_username = _get_current_viewer_username() or ""
        if respect_privacy and self.fas_is_private and viewer_username.lower() != self.username.lower():
            self.anonymize()

    @property
    def groups(self):
        from core.freeipa.group import FreeIPAGroup

        return FreeIPAManager([FreeIPAGroup(cn) for cn in self.groups_list])

    @property
    def user_permissions(self):
        """
        Returns an empty manager as we use groups for permissions.
        """
        return FreeIPAManager([])

    @property
    def pk(self):
        return _session_user_id_for_username(self.username)

    @property
    def id(self):
        return _session_user_id_for_username(self.username)

    def get_username(self):
        return self.username

    @property
    def full_name(self) -> str:
        return (
            self.displayname.strip()
            or self.gecos.strip()
            or self.commonname.strip()
            or f"{self.first_name} {self.last_name}".strip()
            or self.username
        )

    def get_full_name(self) -> str:
        return self.full_name

    def anonymize(self) -> None:
        """Redact private fields in-place if the user opted into privacy.

        This keeps only:
        - username
        - groups (memberof_group)
        - fasIsPrivate itself

        Email is redacted (CRITICAL-01 privacy fix).
        Agreements are computed separately from FreeIPA and are not stored on
        the user object.
        """

        if not self.fas_is_private:
            return

        self.email = ""
        self.first_name = ""
        self.last_name = ""
        self.displayname = ""
        self.gecos = ""
        self.commonname = ""
        self.timezone = None

        self._user_data = {
            "uid": [self.username],
            "mail": [],
            "memberof_group": list(self.groups_list),
            "fasIsPrivate": ["TRUE"],
        }

    def get_short_name(self):
        return self.first_name or self.username

    def get_session_auth_hash(self):
        return salted_hmac('freeipa-user', self.username, secret=settings.SECRET_KEY).hexdigest()

    @classmethod
    def all(cls, *, respect_privacy: bool = True):
        """
        Returns a list of all users from FreeIPA.
        """

        def _fetch_users() -> list[dict[str, object]]:
            result = _with_freeipa_service_client_retry(
                cls.get_client,
                lambda client: client.user_find(o_all=True, o_no_members=False, o_sizelimit=0, o_timelimit=0),
            )
            return result.get('result', [])

        try:
            from django.core.cache import cache

            users = cache.get_or_set(_users_list_cache_key(), _fetch_users) or []
            return [
                cls(username, user_data, respect_privacy=respect_privacy)
                for username, user_data in _directory_user_rows(users)
            ]
        except Exception as e:
            logger.exception(
                f"Failed to list users: {e}",
                extra=current_exception_log_fields(),
            )
            return []

    @classmethod
    def warm_user_cache(cls, usernames: Collection[str]) -> None:
        """Pre-populate individual user cache entries from the all-users list cache.

        If the all-users list is cached, extract matching entries and seed the
        per-user cache so that subsequent ``get()`` calls are instant cache hits.
        Usernames not found in the list are silently skipped (``get()`` will
        fall back to its normal IPA RPC call).
        """
        from django.core.cache import cache

        if not usernames:
            return

        users_data = cache.get(_users_list_cache_key())
        if not users_data:
            # All-users cache is cold — call all() to populate it, which makes
            # a single IPA RPC call, then re-read the cached list.
            cls.all(respect_privacy=False)
            users_data = cache.get(_users_list_cache_key())
            if not users_data:
                return

        wanted = {u.lower() for u in usernames}
        for user_data in users_data:
            if not isinstance(user_data, dict):
                continue
            username = _username_from_row(user_data)
            if username and username.lower() in wanted:
                cache.set(_user_cache_key(username), user_data)

    @classmethod
    def _fetch_full_user(cls, client: ClientMeta, username: str):
        """Return a single user's full attribute dict.

        Prefer user_show (returns full attribute set including custom schema
        like Fedora's FAS fields). Fallback to user_find if needed.

        Returns None only when FreeIPA says the user does not exist; any other failure (timeout,
        5xx, malformed reply) propagates so callers cannot mistake an outage for a missing user.
        """
        # FreeIPA treats an empty option as absent, so user_find(o_uid="") could return an arbitrary user.
        if not username:
            return None

        try:
            res = client.user_show(username, o_all=True, o_no_members=False)
            if res and 'result' in res:
                return res['result']
        except exceptions.NotFound:
            logger.debug("FreeIPA user_show found no user username=%s", username)

        res = client.user_find(o_uid=username, o_all=True, o_no_members=False)
        if res and res.get('count', 0) > 0:
            return res['result'][0]
        return None

    @classmethod
    def get(cls, username, *, respect_privacy: bool = True):
        """
        Fetch a single user by username.
        """
        from django.core.cache import cache

        # FreeIPA names are case-insensitive; canonical here so tokens, logs and emails carry one spelling.
        username = normalize_freeipa_name(username)
        if not username:
            return None

        cache_key = _user_cache_key(username)
        cached_data = cache.get(cache_key)

        if cached_data is not None:
            return cls(username, cached_data, respect_privacy=respect_privacy)

        try:
            user_data = _with_freeipa_service_client_retry(
                cls.get_client,
                lambda client: cls._fetch_full_user(client, username),
            )
            if user_data is not None:
                cache.set(cache_key, user_data)
                return cls(username, user_data, respect_privacy=respect_privacy)
        except Exception as e:
            logger.exception(
                f"Failed to get user username={username}: {e}",
                extra=current_exception_log_fields(),
            )
            raise
        return None

    @classmethod
    def find_by_email(cls, email: str) -> FreeIPAUser | None:
        email = email.strip().lower()
        if not email:
            return None

        def _do(client: ClientMeta):
            return client.user_find(
                o_mail=email,
                o_all=False,
                o_no_members=True,
                o_sizelimit=1,
                o_timelimit=0,
            )

        try:
            res = _with_freeipa_service_client_retry(cls.get_client, _do)
            if not isinstance(res, dict) or res.get("count", 0) <= 0:
                return None

            first = (res.get("result") or [None])[0]
            if not isinstance(first, dict):
                return None

            username = _username_from_row(first).lower()
            if not username:
                return None

            return cls(username, first)
        except Exception as e:
            logger.exception(
                f"Failed to find user by email email={email}: {e}",
                extra=current_exception_log_fields(),
            )
            return None

    @classmethod
    def find_lightweight_by_usernames(cls, usernames: Collection[str]) -> dict[str, FreeIPAUser]:
        normalized_usernames = sorted({username.lower() for username in usernames if username})
        if not normalized_usernames:
            return {}

        def _lookup_chunk(chunk_usernames: list[str]) -> dict[str, FreeIPAUser]:
            def _do(client: ClientMeta) -> dict[str, FreeIPAUser]:
                users_by_username: dict[str, FreeIPAUser] = {}
                for username in chunk_usernames:
                    result = client.user_find(
                        o_uid=username,
                        o_all=False,
                        o_no_members=True,
                        o_sizelimit=1,
                        o_timelimit=0,
                    )
                    if not isinstance(result, dict) or result.get("count", 0) <= 0:
                        continue

                    first = (result.get("result") or [None])[0]
                    if not isinstance(first, dict):
                        continue

                    resolved_username = _username_from_row(first).lower()
                    if resolved_username:
                        users_by_username[resolved_username] = cls(resolved_username, first)

                return users_by_username

            return _with_freeipa_service_client_retry(cls.get_client, _do)

        try:
            if len(normalized_usernames) <= _LIGHTWEIGHT_LOOKUP_SERIAL_THRESHOLD:
                return _lookup_chunk(normalized_usernames)

            chunk_size = max(1, _LIGHTWEIGHT_LOOKUP_CHUNK_SIZE)
            username_chunks = [
                normalized_usernames[index:index + chunk_size]
                for index in range(0, len(normalized_usernames), chunk_size)
            ]
            if len(username_chunks) == 1:
                return _lookup_chunk(normalized_usernames)

            max_workers = max(1, min(_LIGHTWEIGHT_LOOKUP_MAX_WORKERS, len(username_chunks)))
            if max_workers == 1:
                return _lookup_chunk(normalized_usernames)

            viewer_username = _get_current_viewer_username()

            def _lookup_chunk_as_viewer(chunk_usernames: list[str]) -> dict[str, FreeIPAUser]:
                # Privacy redaction reads the viewer from a thread-local, which worker threads don't inherit.
                set_current_viewer_username(viewer_username)
                try:
                    return _lookup_chunk(chunk_usernames)
                finally:
                    clear_current_viewer_username()
                    # The breaker's cache reads open a connection in this thread, and with
                    # persistent connections nothing closes it once the pool is gone.
                    connection.close()

            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                chunk_futures = [
                    executor.submit(_lookup_chunk_as_viewer, chunk_usernames)
                    for chunk_usernames in username_chunks
                ]

                users_by_username: dict[str, FreeIPAUser] = {}
                for chunk_future in chunk_futures:
                    users_by_username.update(chunk_future.result())
                return users_by_username
        except Exception as e:
            logger.exception(
                f"Failed to find lightweight users usernames={normalized_usernames}: {e}",
                extra=current_exception_log_fields(),
            )
            return {}

    @classmethod
    def find_usernames_by_email(cls, email: str) -> list[str]:
        normalized = email.strip().lower()
        if not normalized:
            return []

        def _do(client: ClientMeta):
            return client.user_find(o_mail=normalized, o_all=True, o_no_members=False)

        try:
            res = _with_freeipa_service_client_retry(cls.get_client, _do)
        except Exception:
            logger.exception(
                "Failed to find users by email",
                extra=current_exception_log_fields(),
            )
            return []

        if not isinstance(res, dict) or res.get("count", 0) <= 0:
            return []

        results = res.get("result")
        if not isinstance(results, list):
            return []

        usernames: set[str] = set()
        for item in results:
            if not isinstance(item, dict):
                continue
            uid = item.get("uid")
            if isinstance(uid, list):
                values = uid
            else:
                values = [uid]
            for value in values:
                name = str(value or "").strip().lower()
                if name:
                    usernames.add(name)

        return sorted(usernames)

    @classmethod
    def otp_tokens(cls, username: str) -> list[dict[str, object]]:
        """The user's OTP tokens as FreeIPA returns them.

        Raises on any lookup failure or malformed answer instead of returning [], because the login form
        must fail closed: "no tokens" there lets a password-only login through.
        """
        # An empty owner filter would list tokens of every user.
        if not username.strip():
            return []
        res = _with_freeipa_service_client_retry(
            cls.get_client, lambda client: client.otptoken_find(o_ipatokenowner=username, o_all=True)
        )
        tokens = res["result"]
        if not isinstance(tokens, list):
            raise TypeError(f"Unexpected otptoken_find result for {username}: {tokens!r}")
        return tokens

    @classmethod
    def create(cls, username, **kwargs):
        """
        Create a new user in FreeIPA.
        kwargs should match FreeIPA user_add arguments (e.g., givenname, sn, mail, password).
        """
        try:
            givenname = kwargs.pop('givenname', None) or kwargs.pop('first_name', None)
            sn = kwargs.pop('sn', None) or kwargs.pop('last_name', None)
            if not givenname or not sn:
                raise ValueError('FreeIPA user creation requires givenname/first_name and sn/last_name')

            ipa_kwargs: dict[str, object] = dict(_derived_name_attrs(str(givenname), str(sn), username))
            cn = ipa_kwargs.pop("o_cn")

            mail = kwargs.pop('mail', None) or kwargs.pop('email', None)
            if mail:
                ipa_kwargs['o_mail'] = mail

            password = kwargs.pop('password', None) or kwargs.pop('userpassword', None)
            if password:
                ipa_kwargs['o_userpassword'] = password

            for key, value in kwargs.items():
                if key.startswith(('o_', 'a_')):
                    ipa_kwargs[key] = value
                else:
                    ipa_kwargs[f"o_{key}"] = value

            _with_freeipa_service_client_retry(
                cls.get_client,
                lambda client: client.user_add(username, givenname, sn, cn, **ipa_kwargs),
            )
            _invalidate_users_list_cache()
            return cls.get(username)
        except Exception:
            logger.exception(
                "Failed to create user username=%s",
                username,
                extra=current_exception_log_fields(),
            )
            raise

    def save(self, *args, **kwargs):
        """Persist changes.

        - If called by Django's update_last_login signal (update_fields includes
          only 'last_login'), do nothing (we don't persist last_login).
        - Otherwise, update selected fields in FreeIPA.
        """

        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            update_fields_set = set(update_fields)
            if update_fields_set == {'last_login'}:
                return

        updates = {}
        if self.first_name:
            updates['o_givenname'] = self.first_name
        if self.last_name:
            updates['o_sn'] = self.last_name
        if self.email:
            updates['o_mail'] = self.email

        updates['o_nsaccountlock'] = (not bool(self.is_active))
        updates |= _derived_name_attrs(self.first_name, self.last_name, self.username)

        try:
            if updates:
                try:
                    _with_freeipa_service_client_retry(
                        self.get_client,
                        lambda client: client.user_mod(self.username, **updates),
                    )
                except exceptions.BadRequest as e:
                    if "no modifications to be performed" not in str(e).lower():
                        raise
                    logger.info("FreeIPA user_mod was a no-op username=%s", self.username)

            _invalidate_user_cache(self.username)
            _invalidate_users_list_cache()
            try:
                FreeIPAUser.get(self.username)
            except Exception:
                # Only re-warms the cache (the retry wrapper has logged it); the save itself succeeded.
                pass
        except Exception as e:
            logger.exception(
                "Failed to update user username=%s: %s",
                self.username,
                e,
                extra=current_exception_log_fields(),
            )
            raise

    def delete(self):
        """
        Delete the user from FreeIPA.
        """
        try:
            _with_freeipa_service_client_retry(
                self.get_client,
                lambda client: client.user_del(self.username),
            )
            _invalidate_user_cache(self.username)
            _invalidate_users_list_cache()
        except Exception:
            logger.exception(
                "Failed to delete user username=%s",
                self.username,
                extra=current_exception_log_fields(),
            )
            raise

    def get_all_permissions(self, obj=None):
        if obj is not None:
            return set()
        # Instances are rebuilt from the cached user data on every request, so this lasts one request.
        if self._permission_cache is None:
            self._permission_cache = self.get_group_permissions(obj) | self.get_user_permissions(obj)
        return self._permission_cache

    def get_user_permissions(self, obj=None):
        if obj is not None:
            return set()

        from core.models import FreeIPAPermissionGrant

        username = self.username.lower()
        if not username:
            return set()

        return set(
            FreeIPAPermissionGrant.objects.filter(
                principal_type=FreeIPAPermissionGrant.PrincipalType.user,
                principal_name=username,
            ).values_list("permission", flat=True)
        )

    def has_perm(self, perm, obj=None):
        if self.is_active and self.is_superuser:
            return True
        return perm in self.get_all_permissions(obj)

    def has_perms(self, perm_list, obj=None):
        return all(self.has_perm(perm, obj) for perm in perm_list)

    def has_module_perms(self, app_label):
        if self.is_active and self.is_superuser:
            return True
        return any(perm.startswith(f"{app_label}.") for perm in self.get_all_permissions())

    def get_group_permissions(self, obj=None):
        if obj is not None:
            return set()

        perms = set()
        group_permissions_map = settings.FREEIPA_GROUP_PERMISSIONS

        for group in self.groups_list:
            if group in group_permissions_map:
                perms.update(group_permissions_map[group])

        from core.models import FreeIPAPermissionGrant

        groups =[group.lower() for group in self.groups_list]
        if not groups:
            return perms

        perms.update(
            FreeIPAPermissionGrant.objects.filter(
                principal_type=FreeIPAPermissionGrant.PrincipalType.group,
                principal_name__in=groups,
            ).values_list("permission", flat=True)
        )

        return perms

    def __str__(self):
        return self.username

    def __eq__(self, other):
        return isinstance(other, FreeIPAUser) and self.username == other.username

    def __hash__(self):
        return hash(self.username)

    def add_to_group(self, group_name: str) -> None:
        from core.freeipa.group import FreeIPAGroup

        FreeIPAGroup(group_name).add_member(self.username)

    def remove_from_group(self, group_name: str) -> None:
        from core.freeipa.group import FreeIPAGroup

        FreeIPAGroup(group_name).remove_member(self.username)


class FreeIPAEmailIndex:
    """Email -> lowercase usernames for bulk admin lookups (CSV imports, invitations).

    Built from one unredacted directory listing: admins must match users who hide
    their email on their profile. An email the listing misses (a listing cached
    before the user registered, or a service account that cannot list users) gets
    one exact-email search, so a bulk lookup never matches fewer users than a
    per-email lookup would.
    """

    def __init__(self) -> None:
        self.users = FreeIPAUser.all(respect_privacy=False)
        listed: dict[str, set[str]] = {}
        for user in self.users:
            email = user.email.strip().lower()
            username = user.username.strip().lower()
            if email and username:
                listed.setdefault(email, set()).add(username)
        # Also caches the per-email searches, including misses.
        self._usernames_by_email = {email: sorted(usernames) for email, usernames in listed.items()}

    def usernames_for(self, email: str) -> list[str]:
        normalized = email.strip().lower()
        if not normalized:
            return []
        usernames = self._usernames_by_email.get(normalized)
        if usernames is None:
            usernames = FreeIPAUser.find_usernames_by_email(normalized)
            self._usernames_by_email[normalized] = usernames
        return usernames


__all__ = [
    "_FreeIPAPK",
    "_FreeIPAMeta",
    "DegradedFreeIPAUser",
    "FreeIPAManager",
    "_FreeIPAClientMixin",
    "FreeIPAUser",
    "FreeIPAEmailIndex",
]
