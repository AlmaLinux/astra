from django import forms
from django.test import TestCase

from core.forms_base import StyledForm
from core.forms_organizations import OrganizationEditForm


class _TextareaProbeForm(StyledForm):
    notes = forms.CharField(max_length=5, widget=forms.Textarea)


class _WidgetProbeForm(StyledForm):
    name = forms.CharField()
    choice = forms.ChoiceField(choices=[("a", "A")])
    choices = forms.MultipleChoiceField(choices=[("a", "A")])
    upload = forms.FileField()


class _RequiredProbeForm(StyledForm):
    required_text = forms.CharField(required=True)
    optional_text = forms.CharField(required=False)
    required_checkbox = forms.BooleanField(required=True, label="Confirm")


class FormsStylingSSOTTests(TestCase):
    def test_styled_form_sets_required_widget_attribute_for_required_fields(self) -> None:
        form = _RequiredProbeForm()

        self.assertEqual(form.fields["required_text"].widget.attrs.get("required"), "required")
        self.assertNotIn("required", form.fields["optional_text"].widget.attrs)
        self.assertEqual(form.fields["required_checkbox"].widget.attrs.get("required"), "required")

    def test_textarea_crlf_counts_as_one_character_like_the_browser(self) -> None:
        # Browsers submit textarea line breaks as CRLF but count them as one character
        # for maxlength and the character counter.
        form = _TextareaProbeForm(data={"notes": "ab\r\ncd"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["notes"], "ab\ncd")

    def test_organization_billing_notes_limit_matches_browser_count(self) -> None:
        notes = "\r\n".join(["x" * 99] * 5)  # 499 characters in the browser, 503 submitted
        form = OrganizationEditForm(data={"billing_notes": notes})
        self.assertNotIn("billing_notes", form.errors)
        self.assertEqual(form.fields["billing_notes"].widget.attrs["maxlength"], "500")

    def test_styled_form_uses_bootstrap5_widget_classes(self) -> None:
        # Bootstrap 5's .form-control sets appearance: none, which strips a <select>'s
        # dropdown arrow, and .form-control-file no longer exists.
        form = _WidgetProbeForm()
        classes = {name: field.widget.attrs["class"] for name, field in form.fields.items()}
        self.assertEqual(
            classes,
            {"name": "form-control", "choice": "form-select", "choices": "form-select", "upload": "form-control"},
        )

    def test_styled_form_labels_use_bootstrap5_label_class(self) -> None:
        # Bootstrap 5 dropped the global label margin; labels need .form-label.
        for form in (_WidgetProbeForm(), OrganizationEditForm()):
            for field in form:
                with self.subTest(form=type(form).__name__, field=field.name):
                    self.assertIn('class="form-label', field.label_tag())
