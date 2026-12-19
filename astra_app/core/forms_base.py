"""Shared form base classes for AdminLTE/Bootstrap CSS integration.

All forms that need Bootstrap form-control styling should inherit from
StyledForm (for plain forms) or StyledModelForm (for model forms).
"""

from typing import override

from django import forms
from django.forms.boundfield import BoundField
from django.utils.safestring import SafeString

from core.profanity import validate_no_profanity_or_hate_speech
from core.views_utils import _normalize_str

_NAME_FORBIDDEN_CHARS = frozenset("/:@<>")


def validate_person_name(value: object, *, field_label: str) -> str:
    """Validate a first or last name that validation emails echo to addresses the user chose.

    Without these characters a name cannot carry a link, an address or markup, which is
    what turns the greeting of an official mail into a lure.
    """
    cleaned = _normalize_str(value)
    if _NAME_FORBIDDEN_CHARS.intersection(cleaned):
        raise forms.ValidationError(f"{field_label} cannot contain any of / : @ < >")
    return validate_no_profanity_or_hate_speech(cleaned, field_label=field_label)


class _StyledBoundField(BoundField):
    @override
    def label_tag(
        self,
        contents: str | None = None,
        attrs: dict[str, str] | None = None,
        label_suffix: str | None = None,
        tag: str | None = None,
    ) -> SafeString:
        # Bootstrap 5 dropped the global label margin, and templates can't pass attrs.
        attrs = {"class": "form-label", **(attrs or {})}
        return super().label_tag(contents, attrs, label_suffix, tag)


class _StyledFormMixin:
    """Apply AdminLTE-friendly CSS classes to widgets.

    Mixed into both Form and ModelForm bases.
    """

    bound_field_class = _StyledBoundField

    def _apply_css_classes(self) -> None:
        for _name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            elif isinstance(field.widget, forms.Select):
                # Covers SelectMultiple too; .form-control would strip the dropdown arrow.
                field.widget.attrs.setdefault("class", "form-select")
            elif isinstance(field.widget, forms.Textarea):
                field.widget.attrs.setdefault("class", "form-control")
                field.widget.attrs.setdefault("spellcheck", "true")
            else:
                field.widget.attrs.setdefault("class", "form-control")

            if field.required and not isinstance(field.widget, forms.HiddenInput):
                field.widget.attrs.setdefault("required", "required")

    def _normalize_textarea_newlines(self) -> None:
        """Convert submitted CRLF line breaks in textareas to LF.

        Browsers submit textarea line breaks as CRLF but count them as one character
        for maxlength (and our character counter), so without this a value the browser
        accepts can fail Django's max_length check.
        """
        if not self.is_bound:
            return
        data = self.data.copy()
        for name, field in self.fields.items():
            key = self.add_prefix(name)
            if isinstance(field.widget, forms.Textarea) and key in data:
                data[key] = data[key].replace("\r\n", "\n")
        self.data = data

    def _append_css_class(self, class_name: str) -> None:
        for field in self.fields.values():
            current = str(field.widget.attrs.get("class", "")).strip()
            classes = {css for css in current.split(" ") if css}
            classes.add(class_name)
            field.widget.attrs["class"] = " ".join(sorted(classes))

    def _apply_invalid_classes(self) -> None:
        """Mark invalid widgets with is-invalid for AdminLTE/Bootstrap highlighting."""
        for name in self.errors.keys():
            if name not in self.fields:
                continue
            widget = self.fields[name].widget
            css = widget.attrs.get("class", "")
            if "is-invalid" not in css:
                widget.attrs["class"] = (css + " is-invalid").strip()


class StyledForm(_StyledFormMixin, forms.Form):
    """Form base that auto-applies Bootstrap CSS classes."""

    @override
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self._apply_css_classes()
        self._normalize_textarea_newlines()

    @override
    def full_clean(self) -> None:
        super().full_clean()
        self._apply_invalid_classes()


class StyledModelForm(_StyledFormMixin, forms.ModelForm):
    """ModelForm base that auto-applies Bootstrap CSS classes."""

    @override
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self._apply_css_classes()
        self._normalize_textarea_newlines()

    @override
    def full_clean(self) -> None:
        super().full_clean()
        self._apply_invalid_classes()
