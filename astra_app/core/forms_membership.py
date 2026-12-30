import datetime
from dataclasses import dataclass
from enum import StrEnum
from typing import override
from urllib.parse import urlsplit

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.utils import timezone

from core.forms_base import StyledForm
from core.membership import (
    get_membership_request_eligibility,
    requestable_membership_types_for_target,
)
from core.membership_constants import (
    MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
    MEMBERSHIP_SHORT_TEXT_MAX_LENGTH,
    MembershipCategoryCode,
)
from core.membership_response_normalization import (
    ADDITIONAL_INFORMATION_HEADER_ALIASES,
    ADDITIONAL_INFORMATION_QUESTION,
    normalize_membership_request_responses,
)
from core.models import MembershipRequest, MembershipType, Organization


class _AnswerKind(StrEnum):
    text = "text"
    url = "url"


@dataclass(frozen=True, slots=True)
class _QuestionSpec:
    name: str
    title: str
    required: bool
    answer_kind: _AnswerKind = _AnswerKind.text
    url_assume_scheme: str | None = None
    placeholder: str = ""
    csv_header_aliases: tuple[str, ...] = ()

    @property
    def field_name(self) -> str:
        return f"q_{self.name.lower().replace(' ', '_')}"

    @property
    def csv_header_candidates(self) -> tuple[str, ...]:
        """Headers a CSV import auto-detects this question's answer column from, best first."""
        return (self.title, self.name, *self.csv_header_aliases, self.field_name, self.field_name.removeprefix("q_"))


_WEB_PORTS = {80, 443}


def http_url_authority_error(url: str) -> str | None:
    """Return a category when the URL's host or port cannot be validated safely, else None.

    URLValidator accepts hostnames that cannot be IDNA-encoded (they would crash the DNS
    lookup) and any port (which would let applicants aim our requests at arbitrary services).
    """
    split = urlsplit(url)
    try:
        port = split.port
    except ValueError:
        # Unparseable ports are reported as invalid URLs by the callers' own parsing.
        return None
    if port is not None and port not in _WEB_PORTS:
        return "invalid_port"
    if split.hostname:
        try:
            split.hostname.encode("idna")
        except UnicodeError:
            return "invalid_hostname"
    return None


def _validate_http_url_authority(value: str) -> None:
    if http_url_authority_error(value) is not None:
        raise ValidationError("Enter a valid web address (hostname and port 80 or 443).", code="invalid")


class _AssumedSchemeURLField(forms.URLField):
    default_validators = [URLValidator(schemes=["http", "https"]), _validate_http_url_authority]

    def __init__(
        self,
        *,
        assume_scheme: str,
        **kwargs,
    ) -> None:
        self._assume_scheme = assume_scheme
        super().__init__(**kwargs)

    def to_python(self, value) -> str | None:
        normalized = super().to_python(value)
        if normalized and "://" not in normalized:
            return f"{self._assume_scheme}://{normalized}"
        return normalized


class _HttpURLField(forms.URLField):
    default_validators = [URLValidator(schemes=["http", "https"])]


class MembershipRequestForm(StyledForm):
    _INDIVIDUAL_QUESTIONS: tuple[_QuestionSpec, ...] = (
        _QuestionSpec(
            name="Contributions",
            title=(
                "Please provide a summary of your contributions to the AlmaLinux Community, including links if appropriate."
            ),
            required=True,
        ),
    )

    _MIRROR_QUESTIONS: tuple[_QuestionSpec, ...] = (
        _QuestionSpec(
            name="Domain",
            title="Domain name of the mirror",
            required=True,
            answer_kind=_AnswerKind.url,
            url_assume_scheme="https",
            placeholder="https://almalinux.mydomain.com",
        ),
        _QuestionSpec(
            name="Pull request",
            title="Please provide a link to your pull request on https://github.com/AlmaLinux/mirrors/",
            required=True,
            answer_kind=_AnswerKind.url,
            url_assume_scheme="https",
            placeholder="https://github.com/AlmaLinux/mirrors/pull/620",
        ),
        _QuestionSpec(
            name=ADDITIONAL_INFORMATION_QUESTION,
            title="Please provide any additional information the Membership Committee should know",
            required=False,
            csv_header_aliases=ADDITIONAL_INFORMATION_HEADER_ALIASES,
        ),
    )

    _SPONSORSHIP_QUESTIONS: tuple[_QuestionSpec, ...] = (
        _QuestionSpec(
            name="Sponsorship details",
            title="Please describe your organization's sponsorship goals and planned community participation.",
            required=True,
        ),
    )

    membership_type = forms.ModelChoiceField(
        queryset=MembershipType.objects.enabled().ordered_for_display(),
        empty_label=None,
        to_field_name="code",
    )

    q_contributions = forms.CharField(
        required=False,
        max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
        widget=forms.Textarea(attrs={"rows": 6, "spellcheck": "true"}),
    )
    q_domain = forms.CharField(required=False, max_length=MEMBERSHIP_SHORT_TEXT_MAX_LENGTH)
    q_pull_request = forms.CharField(required=False, max_length=MEMBERSHIP_SHORT_TEXT_MAX_LENGTH)
    q_additional_information = forms.CharField(
        required=False,
        max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
        widget=forms.Textarea(attrs={"rows": 4, "spellcheck": "true"}),
    )
    q_sponsorship_details = forms.CharField(
        required=False,
        max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
        widget=forms.Textarea(attrs={"rows": 4, "spellcheck": "true"}),
    )

    @classmethod
    def _question_spec_by_name(cls) -> dict[str, _QuestionSpec]:
        return {spec.name: spec for spec in cls.all_question_specs()}

    @classmethod
    def _field_for_spec(cls, spec: _QuestionSpec) -> forms.Field:
        if spec.answer_kind != _AnswerKind.url:
            raise ValueError(f"Spec {spec.name!r} is not a URL question")
        placeholder_attrs = {"placeholder": spec.placeholder} if spec.placeholder else {}
        if spec.url_assume_scheme:
            # Use a plain text input so browsers don't reject bare domains.
            # We still validate on submit via Django, and add client-side JS validation.
            return _AssumedSchemeURLField(
                required=False,
                max_length=MEMBERSHIP_SHORT_TEXT_MAX_LENGTH,
                assume_scheme=spec.url_assume_scheme,
                widget=forms.TextInput(attrs={"inputmode": "url", "autocomplete": "url", **placeholder_attrs}),
            )
        return _HttpURLField(
            required=False, max_length=MEMBERSHIP_SHORT_TEXT_MAX_LENGTH, widget=forms.URLInput(attrs=placeholder_attrs)
        )

    @classmethod
    def question_specs_for_membership_type(cls, membership_type: MembershipType) -> tuple[_QuestionSpec, ...]:
        category_id = membership_type.category_id
        if category_id == MembershipCategoryCode.mirror:
            return cls._MIRROR_QUESTIONS
        if category_id == MembershipCategoryCode.sponsorship:
            return cls._SPONSORSHIP_QUESTIONS
        return cls._INDIVIDUAL_QUESTIONS

    @classmethod
    def all_question_specs(cls) -> tuple[_QuestionSpec, ...]:
        return (*cls._INDIVIDUAL_QUESTIONS, *cls._MIRROR_QUESTIONS, *cls._SPONSORSHIP_QUESTIONS)

    @override
    def __init__(self, *args, username: str | None = None, organization: Organization | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)

        if username is None and organization is None:
            raise ValueError("MembershipRequestForm requires a username or organization.")

        for spec in self.all_question_specs():
            if spec.answer_kind == _AnswerKind.url:
                self.fields[spec.field_name] = self._field_for_spec(spec)
            self.fields[spec.field_name].label = spec.title
            self.fields[spec.field_name].required = False

        self._apply_css_classes()
        self._append_css_class("w-100")

        eligibility = get_membership_request_eligibility(username=username, organization=organization)
        self._blocked_membership_type_codes = eligibility.blocked_membership_type_codes
        self._pending_membership_category_ids = eligibility.pending_membership_category_ids

        membership_type_field = self.fields["membership_type"]
        assert isinstance(membership_type_field, forms.ModelChoiceField)
        membership_type_field.queryset = requestable_membership_types_for_target(
            username=username,
            organization=organization,
            eligibility=eligibility,
        ).ordered_for_display()

    def clean_membership_type(self) -> MembershipType:
        membership_type: MembershipType = self.cleaned_data["membership_type"]
        if membership_type.category_id in self._pending_membership_category_ids:
            raise ValidationError("You already have a pending request in that category.")
        if membership_type.code in self._blocked_membership_type_codes:
            raise ValidationError("You already have a valid membership of that type.")
        return membership_type

    def clean(self) -> dict[str, object]:
        cleaned = super().clean()
        membership_type: MembershipType | None = cleaned.get("membership_type")
        if membership_type is None:
            return cleaned

        specs = self.question_specs_for_membership_type(membership_type)

        # Another type's answers, such as ones typed before the applicant changed their mind,
        # are neither stored nor a reason to refuse the request.
        for spec in self.all_question_specs():
            if spec not in specs:
                self.errors.pop(spec.field_name, None)
                cleaned.pop(spec.field_name, None)

        for spec in specs:
            # Missing when the field failed its own validation.
            value = cleaned.get(spec.field_name, "")
            cleaned[spec.field_name] = value
            if spec.required and not value:
                self.add_error(spec.field_name, "This field is required.")

        return cleaned

    def responses(self) -> list[dict[str, str]]:
        membership_type: MembershipType = self.cleaned_data["membership_type"]
        specs = self.question_specs_for_membership_type(membership_type)
        out: list[dict[str, str]] = []
        for spec in specs:
            value = self.cleaned_data.get(spec.field_name, "")
            if value or spec.required:
                out.append({spec.name: value})
        return out


class MembershipRejectForm(StyledForm):
    reason = forms.CharField(
        required=False,
        max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
        widget=forms.Textarea(attrs={"rows": 3, "spellcheck": "true"}),
    )


class MembershipRequestUpdateResponsesForm(StyledForm):
    def __init__(self, *args, membership_request: MembershipRequest, **kwargs) -> None:
        super().__init__(*args, **kwargs)

        self._question_specs: list[_QuestionSpec] = []
        normalized_responses = normalize_membership_request_responses(responses=membership_request.responses)
        known_specs = MembershipRequestForm._question_spec_by_name()
        # Questions the type requires now, including any added since this request was submitted.
        required_names = {
            spec.name
            for spec in MembershipRequestForm.question_specs_for_membership_type(membership_request.membership_type)
            if spec.required
        }
        answered_names = {question_name for question_name, _answer in normalized_responses.entries}
        entries = [*normalized_responses.entries, *((name, "") for name in required_names - answered_names)]

        for question_name, answer in entries:
            spec = _QuestionSpec(name=question_name, title=question_name, required=False)
            if spec.field_name in self.fields:
                continue

            known = known_specs.get(spec.name)
            if known is not None and known.answer_kind == _AnswerKind.url:
                field = MembershipRequestForm._field_for_spec(known)
            else:
                field = forms.CharField(
                    required=False,
                    max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
                    widget=forms.Textarea(attrs={"rows": 4}),
                )
            field.required = question_name in required_names
            field.label = spec.title
            field.initial = answer
            self.fields[spec.field_name] = field
            self._question_specs.append(spec)

        # Always provide a place for clarifications; reuses the same field name
        # so an existing response isn't duplicated.
        extra_spec = _QuestionSpec(
            name=ADDITIONAL_INFORMATION_QUESTION,
            title=ADDITIONAL_INFORMATION_QUESTION,
            required=False,
        )
        initial = normalized_responses.get(ADDITIONAL_INFORMATION_QUESTION)

        if extra_spec.field_name not in self.fields:
            self.fields[extra_spec.field_name] = forms.CharField(
                required=False,
                label=extra_spec.title,
                initial=initial,
                max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
                widget=forms.Textarea(attrs={"rows": 4}),
            )
            self._question_specs.append(extra_spec)

        self._additional_field_name = extra_spec.field_name
        # What the member says to the committee's question; stored with the additional information.
        self.fields["answer"] = forms.CharField(
            required=False,
            label="Your answer",
            max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
            widget=forms.Textarea(attrs={"rows": 4}),
        )

        self._apply_css_classes()
        self._append_css_class("w-100")

    def _additional_information(self, cleaned_data: dict[str, object]) -> str:
        parts = (cleaned_data.get(self._additional_field_name, ""), cleaned_data.get("answer", ""))
        return "\n\n".join(str(part) for part in parts if part)

    @override
    def clean(self) -> dict[str, object]:
        cleaned = super().clean()
        # The combined text is what the next round of questions starts from.
        if cleaned.get("answer") and len(self._additional_information(cleaned)) > MEMBERSHIP_LONG_TEXT_MAX_LENGTH:
            self.add_error(
                "answer",
                f"Your answer and the additional information together must be at most "
                f"{MEMBERSHIP_LONG_TEXT_MAX_LENGTH} characters.",
            )
        return cleaned

    def responses(self) -> list[dict[str, str]]:
        values = {spec.field_name: self.cleaned_data.get(spec.field_name, "") for spec in self._question_specs}
        values[self._additional_field_name] = self._additional_information(self.cleaned_data)
        raw_responses = [{spec.name: values[spec.field_name]} for spec in self._question_specs]
        return normalize_membership_request_responses(responses=raw_responses).as_responses()


class MembershipTerminateForm(StyledForm):
    # Becomes the committee note recorded with the termination; the member never sees it.
    reason = forms.CharField(
        max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH,
        widget=forms.Textarea,
        error_messages={"required": "Give a reason for ending the membership."},
    )


class MembershipUpdateExpiryForm(StyledForm):
    expires_on = forms.DateField(required=True, widget=forms.DateInput(attrs={"type": "date"}))
    # Becomes the committee note recorded with the change.
    expiration_reason = forms.CharField(required=False, max_length=MEMBERSHIP_LONG_TEXT_MAX_LENGTH, widget=forms.Textarea)

    def clean_expires_on(self) -> datetime.date:
        expires_on = self.cleaned_data["expires_on"]
        today_utc = timezone.now().astimezone(datetime.UTC).date()
        if expires_on < today_utc:
            raise ValidationError(
                "Expiration date cannot be earlier than today (UTC). To end the membership now, use Terminate membership."
            )
        # Catches typo years (20226) and keeps later date arithmetic well inside datetime's range.
        latest = today_utc + datetime.timedelta(days=2 * settings.MEMBERSHIP_VALIDITY_DAYS)
        if expires_on > latest:
            raise ValidationError(f"Expiration date cannot be later than {latest:%Y-%m-%d}, two membership terms from today.")
        return expires_on
