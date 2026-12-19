"""FreeIPA user attribute manipulation utilities.

Higher-level helpers for reading, comparing, and persisting FreeIPA user
attributes.  Unlike ``ipa_utils.py`` (zero internal imports by design),
this module imports from ``core.freeipa`` to interact with cached user
data and FreeIPA's ``user_mod`` endpoint.
"""

import logging
import re
from collections.abc import Callable

from python_freeipa import ClientMeta

from core.freeipa.client import _with_freeipa_service_client_retry
from core.freeipa.user import FreeIPAUser, _derived_name_attrs
from core.freeipa.utils import _invalidate_user_cache, _invalidate_users_list_cache
from core.logging_extras import exception_log_fields
from core.views_utils import _normalize_str

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Value formatting
# ---------------------------------------------------------------------------


def _value_to_text(value: object) -> str:
    if isinstance(value, list):
        # Prefer one-per-line for multi-valued attributes.
        return "\n".join([str(v) for v in value if _normalize_str(v)])
    return _normalize_str(value)


def _value_to_csv(value: object) -> str:
    if isinstance(value, list):
        return ", ".join([str(v).strip() for v in value if _normalize_str(v)])
    s = _normalize_str(value)
    if "\n" in s:
        parts = [p.strip() for p in s.replace("\r", "").split("\n") if p.strip()]
        return ", ".join(parts)
    return s


# ---------------------------------------------------------------------------
# Change-building helpers
# ---------------------------------------------------------------------------


def _add_change(
    *,
    delattrs: list[str],
    attr: str,
    current_value: object,
    new_value: object,
    updates: dict[str, object] | None = None,
    setattrs: list[str] | None = None,
    transform: Callable[[str], str] | None = None,
) -> None:
    """Add a change for a single-valued attribute.

    - If unchanged: do nothing
    - If new is empty and current is non-empty: clear via delattr
    - Else: set via the built-in ``o_<attr>`` option in ``updates``, or via
      ``attr=value`` in ``setattrs`` for attributes only reachable through
      FreeIPA's generic setattr (plugin schema such as the FAS attributes)
    """

    if (updates is None) == (setattrs is None):
        raise ValueError("_add_change needs exactly one of updates or setattrs")

    current_s = _normalize_str(current_value)
    new_s = _normalize_str(new_value)

    if transform is not None and new_s:
        new_s = transform(new_s)

    if current_s == new_s:
        return

    if new_s == "":
        if current_s != "":
            delattrs.append(f"{attr}=")
        return

    if setattrs is not None:
        setattrs.append(f"{attr}={new_s}")
    elif updates is not None:
        updates[f"o_{attr}"] = new_s


def _add_change_list_setattr(
    *,
    addattrs: list[str],
    setattrs: list[str],
    delattrs: list[str],
    attr: str,
    current_values: object,
    new_values: list[str],
) -> None:
    """Update a multi-valued attribute using delattr+addattr.

    Avoids ``attr=`` clears by applying a diff:
    - remove values via ``o_delattr: ["attr=value", ...]``
    - add values via ``o_addattr: ["attr=value", ...]``
    """

    if isinstance(current_values, str):
        current_list = [current_values]
    elif isinstance(current_values, list):
        current_list = [str(v) for v in current_values]
    else:
        current_list = []

    current_norm = sorted({_normalize_str(v) for v in current_list if _normalize_str(v)})
    new_norm = sorted({_normalize_str(v) for v in (new_values or []) if _normalize_str(v)})

    if current_norm == new_norm:
        return

    if not new_norm:
        for v in current_norm:
            delattrs.append(f"{attr}={v}")
        return

    to_remove = [v for v in current_norm if v not in new_norm]
    to_add = [v for v in new_norm if v not in current_norm]

    for v in to_remove:
        delattrs.append(f"{attr}={v}")
    for v in to_add:
        addattrs.append(f"{attr}={v}")


# ---------------------------------------------------------------------------
# Text field parsing
# ---------------------------------------------------------------------------


def _split_lines(value: str) -> list[str]:
    lines = [line.strip() for line in (value or "").splitlines()]
    return [line for line in lines if line]


def _split_list_field(value: str) -> list[str]:
    # Allow comma-separated in addition to newlines.
    out: list[str] = []
    for line in _split_lines(value):
        for part in line.split(","):
            p = part.strip()
            if p:
                out.append(p)
    return out


# ---------------------------------------------------------------------------
# Form label lookup
# ---------------------------------------------------------------------------


def _form_label_for_attr(form: object, attr: str) -> str | None:
    fields = getattr(form, "fields", {})
    if attr in fields:
        field = fields[attr]
        return getattr(field, "label", None) or attr

    lower = attr.lower()
    for k, field in fields.items():
        if str(k).lower() == lower:
            return getattr(field, "label", None) or str(k)
    return None


# ---------------------------------------------------------------------------
# User loading
# ---------------------------------------------------------------------------


def _get_full_user(username: str, *, respect_privacy: bool = False) -> FreeIPAUser | None:
    # Settings/profile views patch this single seam in their tests; it also
    # flips the privacy default, since settings always show the user their own data.
    return FreeIPAUser.get(username, respect_privacy=respect_privacy)


# ---------------------------------------------------------------------------
# Attribute persistence (user_mod with retry logic)
# ---------------------------------------------------------------------------


_ATTR_NOT_ALLOWED_RE = re.compile(r"attribute\s+['\"]?([a-zA-Z0-9_-]+)['\"]?\s+not\s+allowed", re.IGNORECASE)


def _parse_not_allowed_attr(exc: Exception) -> str | None:
    message = str(exc) or ""
    m = _ATTR_NOT_ALLOWED_RE.search(message)
    if not m:
        return None
    return m.group(1)


def _attr_name(item: str) -> str:
    # setattr/addattr/delattr items are "attr=value"; a delattr "attr=" clears it.
    return item.split("=", 1)[0]


def _attr_names(values: list[str]) -> list[str]:
    return sorted({_attr_name(item) for item in values})


def _update_user_attrs(
    username: str,
    *,
    direct_updates: dict[str, object] | None = None,
    addattrs: list[str] | None = None,
    setattrs: list[str] | None = None,
    delattrs: list[str] | None = None,
) -> tuple[list[str], bool]:
    """Persist changes to FreeIPA.

    - Built-in user_mod options go in ``direct_updates`` (keys like o_givenname)
    - Generic attribute updates go via ``o_addattr`` / ``o_setattr`` / ``o_delattr``

    Returns: (skipped_attrs, applied)
    - skipped_attrs: list of attribute names FreeIPA rejected as not allowed
    - applied: False if nothing was applied (e.g., all requested attrs were disallowed)
    """

    direct_updates = dict(direct_updates or {})

    # Keep FreeIPA's name-related fields synchronized whenever profile updates
    # touch givenname/sn. Self-service settings use ``user_mod`` directly (not
    # FreeIPAUser.save), so this is the central enforcement point.
    if "o_givenname" in direct_updates or "o_sn" in direct_updates:
        existing = FreeIPAUser.get(username, respect_privacy=False)
        new_first = str(direct_updates.get("o_givenname", existing.first_name if existing is not None else "") or "")
        new_last = str(direct_updates.get("o_sn", existing.last_name if existing is not None else "") or "")
        direct_updates |= _derived_name_attrs(new_first, new_last, username)

    logger.debug(
        "FreeIPA user_mod: username=%s direct_keys=%s addattr_count=%d setattr_count=%d delattr_count=%d",
        username,
        sorted(direct_updates.keys()),
        len(addattrs or []),
        len(setattrs or []),
        len(delattrs or []),
    )

    def _apply(client: ClientMeta) -> tuple[list[str], bool]:
        # Runs inside the retry wrapper, so a session re-login restarts from the full change set.
        skipped_attrs: list[str] = []
        working_addattrs = list(addattrs or [])
        working_setattrs = list(setattrs or [])
        working_delattrs = list(delattrs or [])
        internal_clear_fallback_used = False
        attempts = 0

        while True:
            attempts += 1
            call_updates = dict(direct_updates)
            if working_addattrs:
                call_updates["o_addattr"] = working_addattrs
            if working_setattrs:
                call_updates["o_setattr"] = working_setattrs
            if working_delattrs:
                call_updates["o_delattr"] = working_delattrs

            try:
                client.user_mod(username, **call_updates)
                return skipped_attrs, True
            except Exception as e:
                attr = _parse_not_allowed_attr(e)
                if attr:
                    # Expected on some FreeIPA deployments: certain schema attrs are not editable.
                    logger.info(
                        "FreeIPA user_mod rejected attribute: username=%s attr=%s direct_keys=%s",
                        username,
                        attr,
                        sorted(direct_updates.keys()),
                    )
                    if attempts >= 5:
                        raise

                    new_addattrs = [s for s in working_addattrs if _attr_name(s) != attr]
                    new_setattrs = [s for s in working_setattrs if _attr_name(s) != attr]
                    new_delattrs = [s for s in working_delattrs if _attr_name(s) != attr]
                    if (new_addattrs, new_setattrs, new_delattrs) == (working_addattrs, working_setattrs, working_delattrs):
                        raise

                    skipped_attrs.append(attr)
                    working_addattrs = new_addattrs
                    working_setattrs = new_setattrs
                    working_delattrs = new_delattrs

                    if not direct_updates and not working_addattrs and not working_setattrs and not working_delattrs:
                        # The only attempted changes were for attributes FreeIPA doesn't allow.
                        return skipped_attrs, False
                    continue

                logger.warning(
                    "FreeIPA user_mod failed: username=%s error=%s direct_keys=%s addattr_attrs=%s setattr_attrs=%s delattr_attrs=%s",
                    username,
                    e,
                    sorted(direct_updates.keys()),
                    _attr_names(working_addattrs),
                    _attr_names(working_setattrs),
                    _attr_names(working_delattrs),
                    extra=exception_log_fields(e),
                )

                clear_delattrs = [d for d in working_delattrs if d.endswith("=")]
                if not internal_clear_fallback_used and "internal error" in str(e).lower() and clear_delattrs:
                    internal_clear_fallback_used = True
                    # Some FreeIPA deployments error on ``o_delattr: ["attr="]`` clears.
                    # Retrying by moving clears into setattr keeps other updates intact.
                    logger.info(
                        "FreeIPA clear via delattr hit internal error; retrying clears via setattr: username=%s attrs=%s",
                        username,
                        _attr_names(clear_delattrs),
                    )
                    working_setattrs += [item for item in clear_delattrs if item not in working_setattrs]
                    working_delattrs = [d for d in working_delattrs if d not in clear_delattrs]
                    continue

                # The retry wrapper logs the failure (with traceback) once.
                raise

    skipped_attrs, applied = _with_freeipa_service_client_retry(FreeIPAUser.get_client, _apply)
    if not applied:
        return skipped_attrs, False

    # Invalidate caches so lists/details refresh immediately.
    _invalidate_user_cache(username)
    _invalidate_users_list_cache()

    # Re-warm the user object so the next page load reflects the change. A failed
    # refetch is already logged by the retry wrapper and must not undo the save.
    try:
        FreeIPAUser.get(username, respect_privacy=False)
    except Exception:  # noqa: BLE001, S110  the retry wrapper logged it
        pass

    return skipped_attrs, True
