from django import forms
from django.test import SimpleTestCase

from core.forms_base import StyledForm


class _Plan093ValidationForm(StyledForm):
    required_text = forms.CharField(required=True)
    optional_text = forms.CharField(required=False)
    required_checkbox = forms.BooleanField(required=True, label="Confirm")


class Plan093RealtimeValidationTests(SimpleTestCase):
    def test_styled_form_sets_required_widget_attribute_for_required_fields(self) -> None:
        form = _Plan093ValidationForm()

        self.assertEqual(form.fields["required_text"].widget.attrs.get("required"), "required")
        self.assertNotIn("required", form.fields["optional_text"].widget.attrs)
        self.assertEqual(form.fields["required_checkbox"].widget.attrs.get("required"), "required")
