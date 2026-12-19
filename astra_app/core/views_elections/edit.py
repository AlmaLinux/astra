"""Election draft editor: the Vue page shell and the /api/v1 endpoints it loads and saves through."""

import datetime

from django.conf import settings
from django.db import transaction
from django.forms import BaseForm, BaseModelFormSet
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET
from post_office.models import EmailTemplate

from core import elections_eligibility
from core.election_nominators import nominator_payloads
from core.elections_eligibility import ElectionEligibilityError
from core.form_payloads import form_errors
from core.forms_elections import (
    EXCLUSION_GROUP_CAP_ERROR,
    CandidateWizardFormSet,
    ElectionDetailsForm,
    ElectionVotingEmailForm,
    ExclusionGroupWizardFormSet,
    parse_datetime_local_value,
)
from core.models import (
    Candidate,
    Election,
    ExclusionGroup,
    ExclusionGroupCandidate,
)
from core.permissions import (
    ASTRA_ADD_ELECTION,
    ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE,
    json_permission_required,
    page_permission_required_any,
)
from core.text import normalize_str
from core.user_helpers import full_names_by_username
from core.views_elections._helpers import _get_active_election
from core.views_utils import json_error, json_get_only, json_post_only, url_template

_NOT_DRAFT_ERROR = "Only draft elections can be edited."
_DETAILS_FIELDS = list(ElectionDetailsForm.Meta.fields)
_EMAIL_FIELDS = ["voting_email_template", "voting_email_subject", "voting_email_html", "voting_email_text"]


def _editable_election(election_id: int) -> Election | None:
    """The election being edited; None in create mode (id 0). Unknown ids are 404s."""
    return None if election_id == 0 else _get_active_election(election_id)


@require_GET
@page_permission_required_any({ASTRA_ADD_ELECTION})
def election_edit(request: HttpRequest, election_id: int) -> HttpResponse:
    election = _editable_election(election_id)
    if election is not None and election.status != Election.Status.draft:
        return redirect("election-detail", election_id=election.id)

    return render(
        request,
        "core/election_edit.html",
        {
            "election_id": election_id,
            "is_create": election is None,
            "election_edit_url_template": url_template("election-edit", election_id="election_id"),
            "email_template_save_url_template": url_template("api-email-template-edit", template_id="template_id"),
        },
    )


def _local_iso(value: datetime.datetime | None) -> str | None:
    """Datetimes in the server's timezone, which datetime-local inputs are posted back in."""
    return timezone.localtime(value).isoformat() if value is not None else None


def _editor_payload(election: Election | None) -> dict[str, object]:
    # An unsaved instance carries the model defaults a new election starts from.
    shown = election if election is not None else Election()
    candidates: list[Candidate] = []
    groups: list[ExclusionGroup] = []
    if election is not None:
        candidates = list(Candidate.objects.filter(election=election).order_by("id"))
        groups = list(ExclusionGroup.objects.filter(election=election).order_by("name", "id"))
    # Blank names when FreeIPA can't say, so the editor falls back to the username.
    full_names = full_names_by_username({candidate.freeipa_username for candidate in candidates})
    nominators = nominator_payloads(candidate.nominated_by for candidate in candidates)

    return {
        "election": {
            "id": shown.pk,
            "name": shown.name,
            "description": shown.description,
            "url": shown.url,
            "start_datetime": _local_iso(shown.start_datetime),
            "end_datetime": _local_iso(shown.end_datetime),
            "number_of_seats": shown.number_of_seats,
            "quorum": shown.quorum,
            "eligible_group_cn": shown.eligible_group_cn,
            "auto_start_enabled": shown.auto_start_enabled,
        },
        "candidates": [
            {
                "id": candidate.id,
                "freeipa_username": candidate.freeipa_username,
                "full_name": full_names.get(candidate.freeipa_username, ""),
                **nominators[candidate.nominated_by],
                "description": candidate.description,
                "url": candidate.url,
            }
            for candidate in candidates
        ],
        "exclusion_groups": [
            {
                "id": group.id,
                "name": group.name,
                "max_elected": group.max_elected,
                "candidate_usernames": list(
                    group.candidates.order_by("freeipa_username", "id").values_list("freeipa_username", flat=True)
                ),
            }
            for group in groups
        ],
        "min_membership_age_days": settings.ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS,
    }


@json_get_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_edit_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election = _editable_election(election_id)
    if election is not None and election.status != Election.Status.draft:
        return json_error(_NOT_DRAFT_ERROR, status=400)
    return JsonResponse({"ok": True, **_editor_payload(election)})


def _accept_picked_choices(formset: BaseModelFormSet, *field_names: str) -> None:
    """Let the picker-backed choice fields accept whatever was picked.

    The pickers search the server, so there is no fixed choice list; eligibility is
    checked separately by validate_candidates_for_election.
    """
    for form in formset.forms:
        for name in field_names:
            picked = [value for value in form.data.getlist(form.add_prefix(name)) if value]
            form.fields[name].choices = [(value, value) for value in picked]


def _live_forms(formset: BaseModelFormSet) -> list[BaseForm]:
    """Validated rows the operator kept (not removed)."""
    return [form for form in formset.forms if form.cleaned_data and not form.cleaned_data.get("DELETE")]


def _partial_draft(election: Election | None, details_form: ElectionDetailsForm) -> Election:
    """A draft built from whatever valid details were posted.

    Drafts may be saved incomplete; starting the election validates the fields that
    matter for voting. The URL is never validated at start, so it is only taken from
    the details form when that form accepted it; otherwise the saved value stays.
    """
    data = details_form.data
    draft = election if election is not None else Election(status=Election.Status.draft)
    draft.name = normalize_str(data.get("name"))
    draft.description = str(data.get("description") or "")
    if "url" not in details_form.errors:
        draft.url = details_form.cleaned_data["url"]
    if "eligible_group_cn" in data:
        draft.eligible_group_cn = normalize_str(data.get("eligible_group_cn"))

    parsed_start = parse_datetime_local_value(str(data.get("start_datetime") or ""))
    parsed_end = parse_datetime_local_value(str(data.get("end_datetime") or ""))
    draft.start_datetime = parsed_start or draft.start_datetime or timezone.now()
    # Keep drafts startable only after explicit date completion.
    draft.end_datetime = parsed_end or draft.start_datetime

    try:
        number_of_seats = int(str(data.get("number_of_seats") or ""))
    except ValueError:
        number_of_seats = 0
    if number_of_seats >= 1:
        draft.number_of_seats = number_of_seats

    try:
        quorum = int(str(data.get("quorum") or ""))
    except ValueError:
        quorum = -1
    if 0 <= quorum <= 100:
        draft.quorum = quorum
    return draft


def _add_eligibility_errors(election: Election, candidate_forms: list[BaseForm]) -> bool:
    """Flag ineligible or committee candidates/nominators on their rows; True when all are fine."""
    validation = elections_eligibility.validate_candidates_for_election(
        election=election,
        candidate_usernames=[form.cleaned_data["freeipa_username"] for form in candidate_forms],
        nominator_usernames=[form.cleaned_data["nominated_by"] for form in candidate_forms],
        eligible_group_cn=election.eligible_group_cn,
    )
    ok = True
    for form in candidate_forms:
        username = form.cleaned_data["freeipa_username"]
        nominator = form.cleaned_data["nominated_by"]
        if username in validation.disqualified_candidates:
            form.add_error("freeipa_username", "Election committee members cannot be candidates for this election.")
            ok = False
        elif username in validation.ineligible_candidates:
            form.add_error("freeipa_username", "User is not eligible.")
            ok = False
        if nominator in validation.disqualified_nominators:
            form.add_error("nominated_by", "Election committee members cannot nominate candidates for this election.")
            ok = False
        elif nominator in validation.ineligible_nominators:
            form.add_error("nominated_by", "Selected nominator is not eligible for this election.")
            ok = False
    return ok


def _email_edit_allowed(user: object, election: Election | None, email_form: ElectionVotingEmailForm) -> bool:
    """Whether `user` may save the voting email as posted.

    The email renders each voter's credential, so writing its content needs the system email
    template permission. Without it the editor may still save what is already stored: the
    draft's saved email, the selected template's content, or nothing.
    """
    if user.has_perm(ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE):
        return True

    template_id = email_form.cleaned_data["email_template_id"]
    templates = (
        EmailTemplate.objects.filter(pk=template_id)
        if template_id
        else EmailTemplate.objects.filter(name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME)
    )
    stored = [("", "", ""), *((t.subject or "", t.html_content or "", t.content or "") for t in templates)]
    if election is not None:
        stored.append((election.voting_email_subject, election.voting_email_html, election.voting_email_text))

    # Browsers fold textarea newlines to CRLF, and the form strips the ends.
    def normalized(parts: tuple[str, str, str]) -> tuple[str, ...]:
        return tuple(part.replace("\r\n", "\n").strip() for part in parts)

    posted = tuple(email_form.cleaned_data[field] for field in ("subject", "html_content", "text_content"))
    return normalized(posted) in {normalized(parts) for parts in stored}


def _apply_email(election: Election, email_form: ElectionVotingEmailForm) -> None:
    template_id = email_form.cleaned_data["email_template_id"]
    election.voting_email_template = EmailTemplate.objects.filter(pk=template_id).first() if template_id else None
    election.voting_email_subject = email_form.cleaned_data["subject"]
    election.voting_email_html = email_form.cleaned_data["html_content"]
    election.voting_email_text = email_form.cleaned_data["text_content"]


def _save_candidates_and_groups(
    election: Election,
    candidate_formset: BaseModelFormSet,
    group_formset: BaseModelFormSet,
) -> None:
    for formset in (candidate_formset, group_formset):
        for form in formset.forms:
            if form.cleaned_data.get("DELETE") and form.instance.pk:
                form.instance.delete()

    for form in _live_forms(candidate_formset):
        candidate = form.save(commit=False)
        candidate.election = election
        candidate.save()

    for form in _live_forms(group_formset):
        # Empty extra rows have no cleaned values.
        if not form.cleaned_data.get("name"):
            continue
        group = form.save(commit=False)
        group.election = election
        group.save()

        # Selections that aren't candidates of this election are dropped.
        selected = form.cleaned_data.get("candidate_usernames", [])
        ExclusionGroupCandidate.objects.filter(exclusion_group=group).delete()
        ExclusionGroupCandidate.objects.bulk_create(
            ExclusionGroupCandidate(exclusion_group=group, candidate=candidate)
            for candidate in Candidate.objects.filter(election=election, freeipa_username__in=selected)
        )


def _row_errors(formset: BaseModelFormSet) -> list[dict[str, list[str]]]:
    """Each posted row's field errors, in the order the rows were posted."""
    return [form_errors(form) for form in formset.forms]


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_save_draft_api(request: HttpRequest, election_id: int) -> JsonResponse:
    """Save the editor: election details, voting credential email, candidates and exclusion groups."""
    election = _editable_election(election_id)
    if election is not None and election.status != Election.Status.draft:
        return json_error(_NOT_DRAFT_ERROR, status=400)

    candidates = Candidate.objects.filter(election=election).order_by("id") if election else Candidate.objects.none()
    groups = (
        ExclusionGroup.objects.filter(election=election).order_by("name", "id") if election else ExclusionGroup.objects.none()
    )
    details_form = ElectionDetailsForm(request.POST, instance=election)
    email_form = ElectionVotingEmailForm(request.POST)
    candidate_formset = CandidateWizardFormSet(request.POST, queryset=candidates, prefix="candidates")
    group_formset = ExclusionGroupWizardFormSet(request.POST, queryset=groups, prefix="groups")
    _accept_picked_choices(candidate_formset, "freeipa_username", "nominated_by")
    _accept_picked_choices(group_formset, "candidate_usernames")

    details_valid = details_form.is_valid()
    group_formset.is_valid()  # populates each row's cleaned_data
    if details_valid:
        seats = details_form.cleaned_data["number_of_seats"]
        for form in _live_forms(group_formset):
            if form.cleaned_data.get("max_elected", 0) > seats:
                form.add_error("max_elected", EXCLUSION_GROUP_CAP_ERROR)
    formsets_valid = candidate_formset.is_valid() and group_formset.is_valid()
    email_valid = email_form.is_valid()

    # Saving an existing draft may keep its previously saved email (the operator's answer when
    # they changed the template selection); only a save that writes the posted email is gated.
    writes_email = election is None or request.POST.get("email_save_mode") != "keep_existing"
    if email_valid and writes_email and not _email_edit_allowed(request.user, election, email_form):
        return json_error(
            "Writing a custom voting email needs the system email template permission.", status=403
        )

    eligibility_error = ""
    if formsets_valid and email_valid:
        draft = details_form.save(commit=False) if details_valid else _partial_draft(election, details_form)
        try:
            eligible = _add_eligibility_errors(draft, _live_forms(candidate_formset))
        except ElectionEligibilityError as exc:
            eligible = False
            eligibility_error = str(exc)
        # A draft needs a name (reported by the details form); other details may be incomplete.
        if eligible and draft.name:
            update_fields = _DETAILS_FIELDS
            if writes_email:
                _apply_email(draft, email_form)
                update_fields = [*update_fields, *_EMAIL_FIELDS]
            with transaction.atomic():
                if election is None:
                    draft.save()
                else:
                    # The eligibility walk above is slow, so a start or delete may have landed
                    # meanwhile. Re-check under a row lock, and write only the editor's own
                    # columns so nothing a concurrent writer set (status, automation) is reverted.
                    if not Election.objects.select_for_update().filter(pk=election.pk, status=Election.Status.draft).exists():
                        return json_error(_NOT_DRAFT_ERROR, status=400)
                    draft.save(update_fields=[*update_fields, "updated_at"])
                _save_candidates_and_groups(draft, candidate_formset, group_formset)
            return JsonResponse({"ok": True, "election": {"id": draft.id}})

    errors = form_errors(details_form) | form_errors(email_form)
    non_form_errors = [
        str(error) for formset in (candidate_formset, group_formset) for error in formset.non_form_errors()
    ]
    if non_form_errors:
        errors["__all__"] = [*errors.get("__all__", []), *non_form_errors]
    payload: dict[str, object] = {
        "ok": False,
        "errors": errors,
        "candidate_errors": _row_errors(candidate_formset),
        "group_errors": _row_errors(group_formset),
    }
    if eligibility_error:
        payload["error"] = eligibility_error
    return JsonResponse(payload, status=400)


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_delete_draft_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election = _get_active_election(election_id)
    with transaction.atomic():
        # Re-read under a row lock so an election started since it was loaded isn't deleted.
        if not Election.objects.select_for_update().filter(pk=election.pk, status=Election.Status.draft).exists():
            return json_error("Only draft elections can be deleted.", status=400)
        election.delete()
    return JsonResponse({"ok": True})
