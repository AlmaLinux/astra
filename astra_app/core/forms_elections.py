import datetime
from copy import copy
from typing import override

from django import forms
from django.conf import settings
from django.forms import BaseForm, BaseModelFormSet, model_to_dict, modelformset_factory
from django.utils import timezone

from core.forms_base import StyledForm, StyledModelForm
from core.freeipa.exceptions import FreeIPAMisconfiguredError, FreeIPAUnavailableError
from core.freeipa.group import get_freeipa_group_for_elections
from core.models import Candidate, Election, ExclusionGroup
from core.templated_email import validate_election_email_html, validate_email_template_sources

_DATETIME_LOCAL_INPUT_FORMATS: list[str] = [
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    *list(settings.DATETIME_INPUT_FORMATS),
]


END_AFTER_START_ERROR = "The end must be after the start."
END_IN_THE_PAST_ERROR = "The end date must be in the future. Extend it before starting the election."


def end_is_over(end_datetime: datetime.datetime, *, now: datetime.datetime) -> bool:
    """Whether a start at `now` would open an election that has already ended."""
    return end_datetime <= now


def parse_datetime_local_value(raw_value: str | datetime.datetime) -> datetime.datetime | None:
    if isinstance(raw_value, datetime.datetime):
        parsed = raw_value
    else:
        raw = str(raw_value or "").strip()
        if not raw:
            return None
        try:
            parsed = datetime.datetime.fromisoformat(raw)
        except ValueError:
            return None
    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed)
    return parsed


def is_self_nomination(*, candidate_username: str, nominator_username: str) -> bool:
    if not candidate_username or not nominator_username:
        return False
    return candidate_username.lower() == nominator_username.lower()


class ElectionDetailsForm(StyledModelForm):
    eligible_group_cn = forms.ChoiceField(required=False, choices=[("", "")])

    number_of_seats = forms.IntegerField(
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control smallNumber", "min": 1, "step": 1}),
        initial=1,
    )
    quorum = forms.IntegerField(
        min_value=0,
        max_value=100,
        initial=10,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control smallNumber",
                "min": 0,
                "max": 100,
                "step": 1,
            }
        ),
    )
    start_datetime = forms.DateTimeField(
        input_formats=_DATETIME_LOCAL_INPUT_FORMATS,
        widget=forms.DateTimeInput(attrs={"class": "form-control js-datetime-picker", "type": "datetime-local"}),
    )
    end_datetime = forms.DateTimeField(
        input_formats=_DATETIME_LOCAL_INPUT_FORMATS,
        widget=forms.DateTimeInput(attrs={"class": "form-control js-datetime-picker", "type": "datetime-local"}),
    )

    class Meta:
        model = Election
        fields = [
            "name",
            "description",
            "url",
            "start_datetime",
            "end_datetime",
            "number_of_seats",
            "quorum",
            "eligible_group_cn",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3, "spellcheck": "true"}),
            "url": forms.URLInput(attrs={"class": "form-control"}),
        }

    def clean(self) -> dict[str, object]:
        cleaned = super().clean()

        start_dt = cleaned.get("start_datetime")
        end_dt = cleaned.get("end_datetime")

        if isinstance(start_dt, datetime.datetime):
            cleaned["start_datetime"] = parse_datetime_local_value(start_dt)
        if isinstance(end_dt, datetime.datetime):
            cleaned["end_datetime"] = parse_datetime_local_value(end_dt)

        start_dt = cleaned.get("start_datetime")
        end_dt = cleaned.get("end_datetime")
        if isinstance(start_dt, datetime.datetime) and isinstance(end_dt, datetime.datetime):
            if end_dt <= start_dt:
                self.add_error("end_datetime", END_AFTER_START_ERROR)

        return cleaned

    @override
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # The editor's group picker searches the server, so the only valid choice is the
        # current selection; clean_eligible_group_cn checks the group exists.
        raw = str(self.data.get("eligible_group_cn") or "").strip()
        choices: list[tuple[str, str]] = [("", "")]
        if raw:
            choices.append((raw, raw))
        self.fields["eligible_group_cn"].choices = choices

    def clean_eligible_group_cn(self) -> str:
        cn = self.cleaned_data["eligible_group_cn"]
        if not cn:
            return ""

        try:
            get_freeipa_group_for_elections(cn=cn, require_fresh=False)
        except FreeIPAUnavailableError as exc:
            raise forms.ValidationError(
                "FreeIPA is currently unavailable. Try again later.",
                code="freeipa_unavailable",
            ) from exc
        except FreeIPAMisconfiguredError as exc:
            raise forms.ValidationError("Unknown group.", code="unknown_group") from exc

        return cn


def wrong_values(form: BaseForm) -> dict[str, list[str]]:
    """A form's errors about values that are there, by field.

    A draft may leave fields empty, and a check FreeIPA could not answer says nothing about the draft.
    """
    problems: dict[str, list[str]] = {}
    for field, errors in form.errors.as_data().items():
        messages = [
            str(message)
            for error in errors
            if error.code not in {"required", "freeipa_unavailable"}
            for message in error.messages
        ]
        if messages:
            problems[field] = messages
    return problems


def draft_problems(election: Election) -> dict[str, list[str]]:
    """What is wrong with a saved draft's details, so that it can't start as planned; by field."""
    form = ElectionDetailsForm(model_to_dict(election, fields=ElectionDetailsForm.Meta.fields), instance=copy(election))
    # The other stored details cannot hold a wrong value, or (the URL) play no part in a start.
    problems = {
        field: messages
        for field, messages in wrong_values(form).items()
        if field in {"end_datetime", "eligible_group_cn"}
    }
    if end_is_over(election.end_datetime, now=timezone.now()):
        problems.setdefault("end_datetime", [END_IN_THE_PAST_ERROR])
    return problems


def problems_message(problems: dict[str, list[str]]) -> str:
    """Every problem of a draft in one refusal."""
    return " ".join(message for messages in problems.values() for message in messages)


class ElectionEndDateForm(StyledModelForm):
    """Form for extending an election end datetime.

    When an election is open, the edit UI disables other fields; disabled inputs
    are not submitted by browsers, so we validate just end_datetime.
    """

    class Meta:
        model = Election
        fields = ["end_datetime"]

    # Class-level field overrides Meta.widgets; the explicit definition here
    # ensures input_formats are applied.
    end_datetime = forms.DateTimeField(
        input_formats=_DATETIME_LOCAL_INPUT_FORMATS,
        widget=forms.DateTimeInput(attrs={"class": "form-control js-datetime-picker", "type": "datetime-local"}),
    )

    def clean_end_datetime(self) -> datetime.datetime:
        end_dt = self.cleaned_data["end_datetime"]
        return parse_datetime_local_value(end_dt) or end_dt


class ElectionVotingEmailForm(StyledForm):
    email_template_id = forms.IntegerField(required=False)

    subject = forms.CharField(required=False, widget=forms.TextInput(attrs={"class": "form-control"}))

    html_content = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 10, "spellcheck": "true"}),
    )

    text_content = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 10, "spellcheck": "true"}),
    )

    @override
    def clean(self) -> dict[str, object]:
        # The snapshot is rendered when the election starts; reject here what the engine would refuse then.
        cleaned_data = super().clean()
        if self.errors:
            return cleaned_data
        try:
            validate_email_template_sources(
                name="",
                subject=cleaned_data["subject"],
                html_content=cleaned_data["html_content"],
                text_content=cleaned_data["text_content"],
            )
            validate_election_email_html(cleaned_data["html_content"])
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return cleaned_data


class _UniqueRowsFormSet(BaseModelFormSet):
    """Rejects two live rows with the same value in `unique_field`.

    `election` is not a form field, so the model's (election, field) unique constraints are
    invisible to formset validation and a duplicate would only fail as an IntegrityError mid-save.
    """

    unique_field: str
    duplicate_message: str

    @override
    def clean(self) -> None:
        super().clean()
        seen: set[str] = set()
        for form in self.forms:
            # Rows that failed validation or were removed don't count; an empty extra row has no value.
            if not hasattr(form, "cleaned_data") or form.cleaned_data.get("DELETE"):
                continue
            value = form.cleaned_data.get(self.unique_field)
            if not value:
                continue
            if value in seen:
                raise forms.ValidationError(self.duplicate_message, code="duplicate")
            seen.add(value)


class _UniqueCandidatesFormSet(_UniqueRowsFormSet):
    unique_field = "freeipa_username"
    duplicate_message = "Each candidate can only be listed once."


EXCLUSION_GROUP_OVERLAP_ERROR = (
    "A candidate can be in only one exclusion group; model an intersection as a group of its own."
)


class _UniqueGroupsFormSet(_UniqueRowsFormSet):
    unique_field = "name"
    duplicate_message = "Each exclusion group name can only be used once."

    @override
    def clean(self) -> None:
        super().clean()
        # The count's cap arithmetic is exact only for disjoint groups, so overlaps are refused here
        # as well as at start.
        seen: set[str] = set()
        overlapping: set[str] = set()
        for form in self.forms:
            if not hasattr(form, "cleaned_data") or form.cleaned_data.get("DELETE"):
                continue
            usernames = set(form.cleaned_data.get("candidate_usernames") or [])
            overlapping |= seen & usernames
            seen |= usernames
        if overlapping:
            raise forms.ValidationError(
                f"{EXCLUSION_GROUP_OVERLAP_ERROR} ({', '.join(sorted(overlapping))})", code="overlap"
            )


class CandidateWizardForm(StyledModelForm):
    freeipa_username = forms.ChoiceField(required=True, choices=[], widget=forms.Select(attrs={"class": "form-select alx-select2"}))
    nominated_by = forms.ChoiceField(required=True, choices=[], widget=forms.Select(attrs={"class": "form-select alx-select2"}))

    class Meta:
        model = Candidate
        fields = [
            "freeipa_username",
            "nominated_by",
            "description",
            "url",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 2, "spellcheck": "true"}),
            "url": forms.URLInput(attrs={"class": "form-control"}),
        }

    @override
    def clean(self) -> dict[str, object]:
        cleaned = super().clean()

        # Missing when the field failed its own validation.
        candidate = cleaned.get("freeipa_username") or ""
        nominator = cleaned.get("nominated_by") or ""
        if is_self_nomination(candidate_username=candidate, nominator_username=nominator):
            self.add_error("nominated_by", "Candidates cannot nominate themselves.")

        return cleaned


CandidateWizardFormSet = modelformset_factory(
    Candidate,
    form=CandidateWizardForm,
    formset=_UniqueCandidatesFormSet,
    can_delete=True,
    extra=1,
)


EXCLUSION_GROUP_CAP_ERROR = "An exclusion group cannot allow more winners than the election has seats."


class ExclusionGroupWizardForm(StyledModelForm):
    candidate_usernames = forms.MultipleChoiceField(
        required=False,
        choices=[],
        widget=forms.SelectMultiple(attrs={"class": "form-select", "multiple": "multiple", "size": "6"}),
        help_text="Select candidates included in this group.",
    )

    class Meta:
        model = ExclusionGroup
        fields = [
            "name",
            "max_elected",
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Employees of X",
                }
            ),
            "max_elected": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
        }


ExclusionGroupWizardFormSet = modelformset_factory(
    ExclusionGroup,
    form=ExclusionGroupWizardForm,
    formset=_UniqueGroupsFormSet,
    can_delete=True,
    extra=1,
)
