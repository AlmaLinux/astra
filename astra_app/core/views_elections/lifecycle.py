"""Election lifecycle actions: credential re-send, conclude, extend end date."""
import datetime
import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from post_office.models import EmailTemplate

from core import mail_runs
from core.elections_services import ElectionError, close_tally, emails
from core.elections_services.ballots import pending_voter_credentials
from core.elections_services.start import election_start_preview, open_election_for_start
from core.forms_elections import ElectionEndDateForm, draft_problems, problems_message
from core.logging_extras import current_exception_log_fields
from core.mail_runs import MailRunActive
from core.models import Election, ElectionRoll, MailRun, MailRunKind, VotingCredential
from core.permissions import ASTRA_ADD_ELECTION, json_permission_required
from core.rate_limit import allow_request
from core.templated_email import (
    bulk_save_emails,
    placeholderize_empty_values,
    sendable_email_templates,
    validate_election_email_html,
    validate_email_template_sources,
)
from core.text import normalize_str
from core.views_elections._helpers import (
    _election_email_preview_context,
    _get_active_election,
)
from core.views_utils import (
    get_username,
    json_error,
    json_get_only,
    json_post_only,
    request_data,
    typed_confirmation_matches,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ElectionCredentialResendResult:
    success: bool
    status_code: int
    message: str
    recipient_count: int = 0
    # True when delivery was handed to a background run the caller should poll.
    in_progress: bool = False


def _send_mail_credentials_result(*, request: HttpRequest, election: Election, data: Mapping[str, object]) -> ElectionCredentialResendResult:
    _SENDABLE_STATUSES = {Election.Status.open, Election.Status.closed, Election.Status.tallied}
    if election.status not in _SENDABLE_STATUSES:
        return ElectionCredentialResendResult(
            success=False,
            status_code=400,
            message="Emails can only be sent for open, closed, or tallied elections.",
        )

    target_username = normalize_str(data.get("username"))
    pending_voters_only = data.get("pending_voters_only") is True
    if pending_voters_only and election.status != Election.Status.open:
        return ElectionCredentialResendResult(
            success=False,
            status_code=400,
            message="Pending voters can only be reminded while the election is open.",
        )
    if pending_voters_only and target_username:
        # Answering for one named voter would reveal whether they have voted.
        return ElectionCredentialResendResult(
            success=False,
            status_code=400,
            message="Choose either a single voter or all pending voters, not both.",
        )

    admin_username = get_username(request)

    if not allow_request(
        scope="elections.credential_resend",
        key_parts=[str(election.id), admin_username],
        limit=settings.ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_LIMIT,
        window_seconds=settings.ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_WINDOW_SECONDS,
    ):
        return ElectionCredentialResendResult(
            success=False,
            status_code=429,
            message="Too many resend attempts. Please try again later.",
        )

    # The text to send, and the template the dialog says it comes from.
    raw_template_id = normalize_str(data.get("email_template_id"))
    try:
        template_id = int(raw_template_id) if raw_template_id else None
    except ValueError:
        return ElectionCredentialResendResult(success=False, status_code=400, message="Unknown email template.")
    content = (
        normalize_str(data.get("subject_template")),
        normalize_str(data.get("html_template")),
        normalize_str(data.get("text_template")),
    )
    posted = any(content)
    if not posted:
        if template_id is not None:
            return ElectionCredentialResendResult(success=False, status_code=400, message="The email has no text.")
        # Without a text the invitation goes out, which only fits an open election.
        if election.status != Election.Status.open:
            fitting = emails.election_voter_emails(election)
            if not fitting:
                return ElectionCredentialResendResult(
                    success=False,
                    status_code=400,
                    message="The results email can be sent once the votes are counted.",
                )
            content = fitting[0].content
    subject_template, html_template, text_template = (part or None for part in content)
    # Without a text the sender takes the default invitation by name, so that is what is checked.
    checked = content if any(content) else emails.stored_invitation_content()
    if any(checked):
        refusal = emails.voter_email_refusal(request.user, election, template_id=template_id, content=checked)
        if refusal is not None:
            return ElectionCredentialResendResult(
                success=False, status_code=refusal.status_code, message=refusal.message
            )
    subject, html_content, text_content = checked
    try:
        if posted:
            validate_email_template_sources(
                name="", subject=subject, html_content=html_content, text_content=text_content
            )
        # A stored text nobody posted goes out without an image the sender cannot use.
        validate_election_email_html(html_content, strict_images=posted)
    except ValueError as exc:
        return ElectionCredentialResendResult(success=False, status_code=400, message=str(exc))

    include_credentials = election.status == Election.Status.open

    # For open elections, derive recipients from credentials (which retain
    # freeipa_username).  For closed/tallied elections, credentials are
    # anonymized so we fall back to the eligible-voters group membership.
    if include_credentials:
        credentials_qs = VotingCredential.objects.filter(election=election).exclude(freeipa_username__isnull=True)
        if not credentials_qs.exists():
            return ElectionCredentialResendResult(
                success=False,
                status_code=400,
                message=(
                    "No voting credentials exist for this election. "
                    "Credentials are issued only at election start (draft -> open)."
                ),
            )
        if target_username:
            credential_list = list(
                credentials_qs.filter(freeipa_username=target_username).only("freeipa_username", "public_id")
            )
        elif pending_voters_only:
            credential_list = list(
                pending_voter_credentials(election=election).only("freeipa_username", "public_id")
            )
            if not credential_list:
                return ElectionCredentialResendResult(
                    success=False,
                    status_code=400,
                    message="Every eligible voter has already voted.",
                )
        else:
            credential_list = list(credentials_qs.only("freeipa_username", "public_id"))

        if target_username and not credential_list:
            return ElectionCredentialResendResult(
                success=False,
                status_code=400,
                message="That user does not have a voting credential for this election.",
            )
    else:
        # Closed/tallied: credentials are anonymized, so use the permanent
        # ElectionRoll snapshot that was captured at credential issuance.
        roll_qs = ElectionRoll.objects.filter(election=election)

        if target_username:
            if not roll_qs.filter(freeipa_username=target_username).exists():
                return ElectionCredentialResendResult(
                    success=False,
                    status_code=400,
                    message="That user is not an eligible voter for this election.",
                )
            eligible_usernames = [target_username]
        else:
            eligible_usernames = list(roll_qs.values_list("freeipa_username", flat=True))

        if not eligible_usernames:
            return ElectionCredentialResendResult(
                success=False,
                status_code=400,
                message="No eligible voters found for this election.",
            )

        # Build a lightweight stub list so the delivery loop below works
        # uniformly.  public_id is unused when include_credentials is False.
        credential_list = [
            type("_RollStub", (), {"freeipa_username": username, "public_id": ""})()
            for username in eligible_usernames
        ]

    recipients, _skipped = emails.resolve_election_email_recipients(targets=credential_list)
    if not recipients:
        return ElectionCredentialResendResult(
            success=False,
            status_code=400,
            message="No credential recipients are available (missing email addresses?).",
        )

    email_kind = "voting credential email" if include_credentials else "email"
    # Emailing a whole electorate takes minutes, so the runner does it off the
    # request and reports progress; a single recipient is fast enough to answer inline.
    if not target_username:
        # The two runs would deliver in parallel and every voter would get two credential emails.
        if MailRun.objects.filter(
            kind=MailRunKind.election_start, scope=str(election.id), finished_at__isnull=True
        ).exists():
            return ElectionCredentialResendResult(
                success=False,
                status_code=409,
                message="Credential emails from the start are still being sent.",
            )
        try:
            mail_runs.start(
                kind=MailRunKind.election_reminder,
                scope=str(election.id),
                actor=admin_username,
                spec=emails.election_email_spec(
                    subject_template=subject_template,
                    html_template=html_template,
                    text_template=text_template,
                    include_credentials=include_credentials,
                    # A reminder to the whole electorate must not delay credentials or other mail.
                    priority="low",
                ),
                recipients=emails.election_run_recipients(
                    target.freeipa_username for target in credential_list
                ),
            )
        except MailRunActive:
            return ElectionCredentialResendResult(
                success=False,
                status_code=409,
                message="A reminder for this election is still being sent.",
            )
        in_progress_message = f"Sending {email_kind}s to {len(recipients)} recipients."
        return ElectionCredentialResendResult(
            success=True,
            status_code=200,
            message=in_progress_message,
            recipient_count=len(recipients),
            in_progress=True,
        )

    (recipient,) = recipients
    try:
        queued = emails.send_voting_credential_email(
            election=election,
            username=recipient.username,
            email=recipient.email,
            credential_public_id=recipient.credential_public_id,
            tz_name=recipient.tz_name,
            user=recipient.user,
            subject_template=subject_template,
            html_template=html_template,
            text_template=text_template,
            include_credentials=include_credentials,
            priority="high",
            commit=False,
        )
        # Saved through the bulk path so inline images are linked, as in a run.
        if queued is not None:
            bulk_save_emails([queued])
    except Exception:
        logger.exception("election email: queueing a single email failed", extra=current_exception_log_fields())
        return ElectionCredentialResendResult(
            success=False,
            status_code=400,
            message=_failure_message(1),
        )

    return ElectionCredentialResendResult(
        success=True,
        status_code=200,
        message=f"Queued {email_kind} for 1 recipient.",
        recipient_count=1,
    )


def _failure_message(failure_count: int) -> str:
    failure_label = "email" if failure_count == 1 else "emails"
    return f"Failed to queue {failure_count} {failure_label}."


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
# The dialog's date field is UTC, like the editor's, whatever timezone the manager's profile activates.
@timezone.override(datetime.UTC)
def election_extend_end_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election = _get_active_election(election_id)
    data = request_data(request)

    if not typed_confirmation_matches(data.get("confirm"), election.name):
        return json_error("Confirmation required.", status=400)
    if election.status != Election.Status.open:
        return json_error("Only open elections can be extended.", status=400)

    end_form = ElectionEndDateForm(data, instance=election)
    if not end_form.is_valid():
        return json_error(" ".join(end_form.errors.get("end_datetime") or ["Invalid end datetime."]), status=400)

    try:
        close_tally.extend_election_end_datetime(
            election=election,
            new_end_datetime=end_form.cleaned_data["end_datetime"],
            actor=get_username(request) or None,
        )
    except ElectionError as exc:
        return json_error(str(exc), status=400)

    return JsonResponse({"ok": True, "election": {"id": election.id, "end_datetime": election.end_datetime.isoformat()}})


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_conclude_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election = _get_active_election(election_id)
    data = request_data(request)

    if not typed_confirmation_matches(data.get("confirm"), election.name):
        return json_error("Confirmation required.", status=400)

    actor = get_username(request) or None
    confirm_without_quorum = data.get("confirm_without_quorum") is True
    try:
        close_tally.close_election(
            election=election, actor=actor, confirm_without_quorum=confirm_without_quorum
        )
    except ElectionError as exc:
        return json_error(str(exc), status=400)

    # The close stands even when the tally fails, so this still succeeds; the manager is told
    # why the tally failed and can tally again later.
    tally_error: str | None = None
    if not data.get("skip_tally"):
        try:
            close_tally.tally_election(
                election=election, actor=actor, confirm_without_quorum=confirm_without_quorum
            )
        except ElectionError as exc:
            tally_error = str(exc)

    election.refresh_from_db(fields=["status"])
    return JsonResponse(
        {
            "ok": True,
            "tally_error": tally_error,
            "election": {"id": election.id, "status": election.status},
        }
    )


def _automation_payload(*, election: Election) -> dict[str, object]:
    return {
        "ok": True,
        "election": {
            "id": election.id,
            "status": election.status,
            "auto_start_enabled": election.auto_start_enabled,
            "auto_end_enabled": election.auto_end_enabled,
        },
    }


def _toggle_automation(*, election_id: int, field_name: str, required_status: str) -> JsonResponse:
    with transaction.atomic():
        election = get_object_or_404(Election.objects.active().select_for_update(), pk=election_id)
        if election.status != required_status:
            return json_error(f"Automation can only be changed while the election is {required_status}.", status=400)
        if field_name == "auto_start_enabled":
            # The scheduled start would only refuse it later; switching it off is always allowed.
            if not election.auto_start_enabled and (problems := draft_problems(election)):
                return json_error(problems_message(problems), status=400)
            election.auto_start_enabled = not election.auto_start_enabled
        else:
            election.auto_end_enabled = not election.auto_end_enabled
        election.save(update_fields=[field_name, "updated_at"])
    return JsonResponse(_automation_payload(election=election))


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_auto_start_api(request: HttpRequest, election_id: int) -> JsonResponse:
    return _toggle_automation(
        election_id=election_id,
        field_name="auto_start_enabled",
        required_status=Election.Status.draft,
    )


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_auto_end_api(request: HttpRequest, election_id: int) -> JsonResponse:
    return _toggle_automation(
        election_id=election_id,
        field_name="auto_end_enabled",
        required_status=Election.Status.open,
    )


def _mail_progress_payload(*, election_id: int, kind: MailRunKind) -> dict[str, object] | None:
    progress = mail_runs.read(scope=str(election_id), kind=kind)
    return asdict(progress) if progress is not None else None


def _start_payload(*, election: Election) -> dict[str, object]:
    """Automation payload plus the credential delivery progress, if any."""
    return {
        **_automation_payload(election=election),
        "mail_progress": _mail_progress_payload(election_id=election.id, kind=MailRunKind.election_start),
    }


@json_get_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_start_preview_api(request: HttpRequest, election_id: int) -> JsonResponse:
    """Facts shown in the start confirmation dialog before anything is committed."""
    election = _get_active_election(election_id)
    # A started election's preview is moot: the start itself answers that.
    if election.status == Election.Status.draft and (problems := draft_problems(election)):
        return json_error(problems_message(problems), status=400)
    preview = election_start_preview(election=election)
    return JsonResponse({"ok": True, "start_preview": asdict(preview)})


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_start_api(request: HttpRequest, election_id: int) -> JsonResponse:
    # Before the service call: an unknown or hidden id is a 404, not a DoesNotExist 500.
    _get_active_election(election_id, fields=["id"])
    opened = open_election_for_start(
        election_id=election_id,
        scheduled=False,
        actor=get_username(request) or "",
    )
    election = _get_active_election(election_id)

    # A repeated click on a start that is already under way (or finished) is a
    # no-op, not an error: report the election as it stands so the caller can
    # keep showing progress instead of an alarming failure.
    if opened.status == "skipped":
        return JsonResponse(_start_payload(election=election))
    if opened.status != "opened":
        # Every unmet start requirement is listed, as form-wide validation errors.
        return JsonResponse(
            {"ok": False, "errors": {"__all__": list(opened.reasons) or ["Election could not be started."]}},
            status=400,
        )

    return JsonResponse(_start_payload(election=election))


@json_get_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_mail_progress_api(request: HttpRequest, election_id: int) -> JsonResponse:
    """Poll target for a bulk election email run started by this operator."""
    election = _get_active_election(election_id)
    raw_kind = str(request.GET.get("kind") or MailRunKind.election_start)
    if raw_kind not in {MailRunKind.election_start, MailRunKind.election_reminder}:
        return json_error("Unknown email run.", status=400)

    return JsonResponse(
        {
            "ok": True,
            "election": {"id": election.id, "status": election.status},
            "mail_progress": _mail_progress_payload(election_id=election.id, kind=MailRunKind(raw_kind)),
        }
    )


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_tally_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election = _get_active_election(election_id)
    data = request_data(request)
    if not typed_confirmation_matches(data.get("confirm"), election.name):
        return json_error("Confirmation required.", status=400)

    try:
        close_tally.tally_election(
            election=election,
            actor=get_username(request) or None,
            confirm_without_quorum=data.get("confirm_without_quorum") is True,
        )
    except ElectionError as exc:
        return json_error(str(exc), status=400)

    election.refresh_from_db(fields=["status"])
    return JsonResponse({"ok": True, "election": {"id": election.id, "status": election.status}})


@json_post_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_send_mail_credentials_api(request: HttpRequest, election_id: int) -> JsonResponse:
    election = _get_active_election(election_id)
    result = _send_mail_credentials_result(request=request, election=election, data=request_data(request))
    if not result.success:
        return json_error(result.message, status=result.status_code)

    payload: dict[str, object] = {
        "ok": True,
        "message": result.message,
        "recipient_count": result.recipient_count,
    }
    if result.in_progress:
        # Delivery runs in the background; hand back the seeded record so the
        # caller can render a progress bar before its first poll returns.
        payload["mail_progress"] = _mail_progress_payload(
            election_id=election.id,
            kind=MailRunKind.election_reminder,
        )
    return JsonResponse(payload)


def _credential_email_variable_examples(
    request: HttpRequest,
    election: Election,
    *,
    preview_username: str | None = None,
) -> list[dict[str, str]]:
    """Build variable examples pre-filled from the real election data.

    Derives the variable list from ``_election_email_preview_context``,
    excluding the secret per-recipient keys. Empty values show as the same
    placeholders the rendered preview uses.
    """
    ctx = placeholderize_empty_values(
        _election_email_preview_context(request=request, election=election, preview_username=preview_username)
    )

    return [
        {"name": name, "example": str(value)}
        for name, value in ctx.items()
        if name not in emails.CREDENTIAL_EMAIL_SECRET_VARIABLES
    ]


@json_get_only
@json_permission_required(ASTRA_ADD_ELECTION)
def election_credential_email_template_api(request: HttpRequest, election_id: int) -> JsonResponse:
    """Return the election's credential email template content and available variables.

    Election id 0 is the edit page's not-yet-saved election, which starts from the default template.
    """
    election = _get_active_election(election_id) if election_id else Election(status=Election.Status.draft)

    preview_username = normalize_str(request.GET.get("preview_username")) or None

    subject, html_content, text_content = emails.resolve_election_email_template(election=election)

    # Template selector options.
    templates = list(sendable_email_templates())
    template_options = [
        {"id": t.pk, "name": t.name}
        for t in templates
    ]

    # Determine selected template: FK on election, or default.
    selected_template_id: int | None = None
    if election.voting_email_template_id is not None:
        selected_template_id = election.voting_email_template_id
    else:
        default = EmailTemplate.objects.filter(
            name=settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME,
        ).only("pk").first()
        if default is not None:
            selected_template_id = default.pk

    return JsonResponse({
        "subject": subject,
        "html_content": html_content,
        "text_content": text_content,
        "variables": _credential_email_variable_examples(
            request, election, preview_username=preview_username,
        ),
        "template_options": template_options,
        "selected_template_id": selected_template_id,
        # What the dialogs that email voters offer.
        "emails": [asdict(email) for email in emails.election_voter_emails(election)],
    })
