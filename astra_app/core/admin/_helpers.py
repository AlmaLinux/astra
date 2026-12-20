from typing import override

from django import forms

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.user_labels import user_choice_with_fallback


def _duallistbox_widget(*, size: int = 14) -> forms.SelectMultiple:
    """Reusable dual-list-box widget used across FreeIPA admin forms."""
    return forms.SelectMultiple(attrs={"class": "form-select alx-duallistbox", "size": size})


class _RenderedSetHiddenInput(forms.MultipleHiddenInput):
    """Hidden copy of the values a set field showed, which stays distinguishable when empty.

    An empty set renders no inputs at all, so a bare MultipleHiddenInput cannot tell "the
    page showed nothing" from "the page sent no baseline". The blank entry marks the baseline.
    """

    @override
    def format_value(self, value):
        return [*super().format_value(value), ""]

    @override
    def value_from_datadict(self, data, files, name):
        values = super().value_from_datadict(data, files, name)
        return [v for v in values if v] if values else None


class RenderedSetField(forms.MultipleChoiceField):
    """Multiple-choice field that posts back the set it rendered, so saves can apply only the admin's edits."""

    hidden_widget = _RenderedSetHiddenInput

    @override
    def __init__(self, **kwargs):
        super().__init__(show_hidden_initial=True, **kwargs)


class FreeIPAFormMixin:
    """Mixin for FreeIPA-backed ModelForms that have no DB table.

    Suppresses Django's DB-backed uniqueness checks — FreeIPA enforces
    uniqueness on its own.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._validate_unique = False

    def validate_unique(self):
        return

    def rendered_initial(self, name: str) -> object | None:
        """What the page showed for `name` (a set for set fields); None if the POST carries no baseline.

        On POST the form re-reads FreeIPA for `initial`, so a stale submission only looks
        different from the live state. The hidden initial is the only record of what the admin saw.
        """
        field = self.fields[name]
        raw = field.hidden_widget().value_from_datadict(self.data, self.files, self.add_initial_prefix(name))
        if raw is None:
            return None
        value = field.to_python(raw)
        return set(value) if isinstance(value, list) else value

    def changed_since_render(self, name: str) -> bool:
        """Whether the admin edited `name`; without a baseline, assume they did."""
        rendered = self.rendered_initial(name)
        return rendered is None or self.cleaned_data[name] != rendered


def _merge_group_choices(
    field: forms.Field,
    current_values: list[str],
    base_names: list[str],
) -> None:
    """Ensure *current_values* are selectable in a simple (name, name) choice field."""
    existing = dict(field.choices)
    missing = [v for v in current_values if v not in existing]
    if missing:
        field.choices = [(g, g) for g in (base_names + missing)]


def _merge_user_choices(
    field: forms.Field,
    current_values: list[str],
    base_usernames: list[str],
    users_by_username: dict[str, FreeIPAUser],
) -> None:
    """Ensure *current_values* are selectable in a user choice field with display labels."""
    existing = dict(field.choices)
    missing = [u for u in current_values if u not in existing]
    if missing:
        merged = sorted(set([*base_usernames, *missing]), key=str.lower)
        field.choices = [
            user_choice_with_fallback(u, users_by_username)
            for u in merged
        ]


def _freeipa_user_data() -> tuple[list[str], dict[str, FreeIPAUser]]:
    """Return sorted usernames and username→FreeIPAUser mapping from FreeIPA.

    Unredacted, like the user admin: admins pick users by name here, and a private user would show as a bare username.
    """
    users = FreeIPAUser.all(respect_privacy=False)
    by_username: dict[str, FreeIPAUser] = {u.username: u for u in users if u.username}
    return sorted(by_username, key=str.lower), by_username


def _freeipa_group_names(*, fas: bool | None = None) -> list[str]:
    """Return sorted FreeIPA group CN list, optionally only FAS (True) or only non-FAS (False) groups."""
    return sorted({g.cn for g in FreeIPAGroup.all() if g.cn and (fas is None or fas == bool(g.fas_group))})


def _freeipa_attr_value_to_text(value: object) -> str:
    if isinstance(value, list):
        parts = [str(v).strip() for v in value if str(v).strip()]
        return ", ".join(parts)
    text = str(value).strip()
    return text


def _freeipa_user_attribute_rows(user: FreeIPAUser) -> list[tuple[str, str]]:
    # The admin detail view intentionally iterates FreeIPA's raw payload so operators
    # can inspect attributes that are not mapped onto explicit model properties.
    # In this admin context, `_user_data` is expected on FreeIPA-backed objects.
    # If unavailable, we gracefully skip the attribute table.
    try:
        user_data = user._user_data
    except AttributeError:
        return []

    rows: list[tuple[str, str]] = []
    for key in sorted(user_data, key=str.lower):
        value_text = _freeipa_attr_value_to_text(user_data[key])
        if not value_text:
            continue
        rows.append((key, value_text))
    return rows
