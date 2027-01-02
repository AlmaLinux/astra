import csv
import io
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any, TypedDict, override

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.core.validators import validate_email
from django.http import HttpRequest, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe
from post_office.models import EmailTemplate
from post_office.validators import validate_email_with_name

from core import mail_runs
from core.account_invitations import send_organization_claim_invitation
from core.csv_import_utils import decode_csv_bytes
from core.email_context import system_email_context, user_email_context
from core.form_payloads import form_errors_response, form_field_payload, form_payload
from core.forms_base import StyledForm
from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.mail_attachments import (
    MailAttachment,
    create_post_office_attachments,
    discard_uploaded_mail_attachments,
    mail_attachments_from_tokens,
    store_uploaded_mail_attachments,
    validate_mail_attachments,
)
from core.mail_runs import MailRunActive
from core.models import MailRunKind, MembershipRequest, Organization
from core.permissions import (
    ASTRA_ADD_SEND_MAIL,
    has_any_membership_permission,
    json_permission_required,
    membership_review_permissions,
    page_permission_required_any,
)
from core.rate_limit import charge_counter
from core.templated_email import (
    EmailCheck,
    check_email_template,
    render_templated_email_preview,
    render_templated_email_preview_response,
    sendable_email_templates,
    validate_email_template_sources,
)
from core.text import normalize_str
from core.user_helpers import try_get_user
from core.user_labels import user_choice
from core.views_membership.committee import custom_email_recipient_for_request
from core.views_utils import get_username, json_error, json_get_only, json_post_only, url_template

logger = logging.getLogger(__name__)


# The version changes with the stored shape, so an older entry is left unread.
_CSV_SESSION_KEY = "send_mail_csv_payload_v4"
_PREVIEW_CONTEXT_SESSION_KEY = "send_mail_preview_first_context_v2"
# Each variable of the loaded recipients with how many of them have nothing for it, to check messages against.
_VARIABLES_SESSION_KEY = "send_mail_recipient_variables_v1"
# The variables every user-derived recipient context (users, group, manual) provides.
_USER_VAR_NAMES = ["username", "first_name", "last_name", "email", "full_name"]

# What a message starts from when no template is selected. Typed addresses and many CSVs have no
# `full_name`, hence the default.
_STARTER_SUBJECT = "Important information"
_STARTER_TEXT = 'Hello {{ full_name|default:"there" }},\n\n'
_STARTER_HTML = """{% extends "email-layout" %}{% block content %}
<p>Hello {{ full_name|default:"there" }},</p>

{% endblock %}"""


class LeftOut(TypedDict):
    """A recipient the list named that cannot be mailed: by CSV row, or by username."""

    row: int | None
    username: str | None
    address: str


class Duplicate(TypedDict):
    """An address listed more than once; `rows` only for a CSV. Each listing gets its own email."""

    address: str
    rows: list[int]
    count: int


@dataclass(frozen=True)
class RecipientPreview:
    variables: list[tuple[str, str]]
    recipient_count: int
    first_context: dict[str, str]
    left_out: list[LeftOut] = field(default_factory=list)
    listing: list[dict[str, str]] = field(default_factory=list)
    duplicates: list[Duplicate] = field(default_factory=list)


def _is_deliverable(address: str) -> bool:
    # What queueing the email accepts, so nothing fails there that was counted here.
    try:
        validate_email_with_name(address)
    except ValidationError:
        return False
    return True


def _duplicates(recipients: list[dict[str, str]], rows: list[int]) -> list[Duplicate]:
    positions: dict[str, list[int]] = {}
    for position, recipient in enumerate(recipients):
        positions.setdefault(recipient["email"].lower(), []).append(position)
    return [
        {"address": address, "rows": [rows[i] for i in found] if rows else [], "count": len(found)}
        for address, found in positions.items()
        if len(found) > 1
    ]


def _listing_entry(recipient: dict[str, str]) -> dict[str, str]:
    """Who one recipient is, for the list shown before sending; CSV columns may name them in other ways."""
    name = (
        recipient.get("full_name")
        or recipient.get("name")
        or " ".join(filter(None, (recipient.get("first_name"), recipient.get("last_name"))))
    )
    return {"email": recipient["email"], "name": name, "username": recipient.get("username", "")}


def _best_example_context(*, recipients: list[dict[str, str]], var_names: list[str]) -> dict[str, str]:
    if not recipients:
        return {var: f"-{var}-" for var in var_names}

    best: dict[str, str] = recipients[0]
    best_score = -1

    for ctx in recipients:
        score = 0
        for var in var_names:
            if ctx.get(var):
                score += 1
        if score > best_score:
            best = ctx
            best_score = score
            if best_score >= len(var_names):
                break

    filled = dict(best)
    for var in var_names:
        if not filled.get(var):
            filled[var] = f"-{var}-"
    return filled


def _preview_from_recipients(
    *,
    recipients: list[dict[str, str]],
    var_names: list[str],
    left_out: list[LeftOut] | None = None,
    rows: list[int] | None = None,
) -> RecipientPreview:
    example_context = _best_example_context(recipients=recipients, var_names=var_names)
    variables = [(v, str(example_context.get(v, ""))) for v in var_names]
    return RecipientPreview(
        variables=variables,
        recipient_count=len(recipients),
        first_context=example_context,
        left_out=left_out or [],
        listing=[_listing_entry(recipient) for recipient in recipients],
        duplicates=_duplicates(recipients, rows or []),
    )


def _normalize_identifier(value: str) -> str:
    normalized = re.sub(r"[^0-9A-Za-z]+", "_", value.lower())
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    if not normalized:
        return "field"
    if normalized[0].isdigit():
        return f"field_{normalized}"
    return normalized


def _unique_identifiers(names: Iterable[str]) -> list[str]:
    # A dict for its order; a numbered name can be taken already by a column called just that.
    out: dict[str, None] = {}
    last_number: dict[str, int] = {}
    for raw in names:
        base = _normalize_identifier(raw)
        candidate = base
        while candidate in out:
            last_number[base] = last_number.get(base, 1) + 1
            candidate = f"{base}_{last_number[base]}"
        out[candidate] = None
    return list(out)


def _extra_context_from_query(query: QueryDict) -> dict[str, str]:
    reserved = {
        "template",
        "type",
        "to",
        "cc",
        "bcc",
        "reply_to",
        "action_status",
        "invitation_action",
        "invitation_org_id",
        "attachment",
    }

    raw_items: list[tuple[str, str]] = []
    for key, values in query.lists():
        skey = normalize_str(key)
        if not skey or skey in reserved:
            continue
        cleaned_values = [normalize_str(v) for v in values]
        # A blank value is kept: the link knows the variable, it just has nothing to say.
        raw_items.append((skey, ", ".join([v for v in cleaned_values if v])))

    names = _unique_identifiers(key for key, _value in raw_items)
    return dict(zip(names, (value for _key, value in raw_items), strict=True))


def _apply_extra_context(
    *,
    preview: RecipientPreview,
    recipients: list[dict[str, str]],
    extra_context: dict[str, str],
) -> tuple[RecipientPreview, list[dict[str, str]]]:
    merged_recipients: list[dict[str, str]] = []
    for recipient in recipients:
        merged = dict(recipient)
        for k, v in extra_context.items():
            # Do not override recipient-provided values.
            if k not in merged:
                merged[k] = v
        merged_recipients.append(merged)

    var_names = [v for v, _example in preview.variables]
    for v in extra_context.keys():
        if v not in var_names:
            var_names.append(v)

    if not merged_recipients:
        example_context = {v: str(extra_context.get(v) or f"-{v}-") for v in var_names}
        variables = [(v, str(example_context.get(v, ""))) for v in var_names]
        return (
            replace(preview, variables=variables, first_context=example_context),
            merged_recipients,
        )

    merged = _preview_from_recipients(recipients=merged_recipients, var_names=var_names)
    return (
        replace(preview, variables=merged.variables, first_context=merged.first_context),
        merged_recipients,
    )


def _parse_csv_upload(file_obj) -> tuple[RecipientPreview, list[dict[str, str]], list[str]]:
    """The preview, the recipients and the variable name of each column."""
    # By position, not DictReader: columns may share a header.
    reader = csv.reader(io.StringIO(decode_csv_bytes(file_obj.read()), newline=""))
    headers = [header.strip() for header in next(reader, [])]
    if not headers:
        raise ValueError("CSV is empty.")
    if not any(headers):
        raise ValueError("CSV header row is missing.")

    var_names = _unique_identifiers(headers)
    if "email" not in var_names:
        raise ValueError("CSV must contain an Email column.")

    recipients: list[dict[str, str]] = []
    rows: list[int] = []
    left_out: list[LeftOut] = []
    data_rows = 0
    # Rows are numbered as a spreadsheet shows them: the header is row 1.
    for row_number, row in enumerate(reader, start=2):
        if not row:
            continue
        data_rows += 1
        if data_rows > settings.SEND_MAIL_CSV_MAX_ROWS:
            raise ValueError(f"The CSV has too many rows: the limit is {settings.SEND_MAIL_CSV_MAX_ROWS}.")
        # A short row lacks its last cells, and cells beyond the last header have no name.
        cells = (cell.strip() for cell in row)
        ctx = dict.fromkeys(var_names, "") | dict(zip(var_names, cells, strict=False))
        if _is_deliverable(ctx["email"]):
            recipients.append(ctx)
            rows.append(row_number)
        elif any(ctx.values()):
            left_out.append({"row": row_number, "username": None, "address": ctx["email"]})

    preview = _preview_from_recipients(recipients=recipients, var_names=var_names, left_out=left_out, rows=rows)
    return preview, recipients, var_names


def _preview_from_csv_session_payload(payload: dict[str, Any]) -> tuple[RecipientPreview, list[dict[str, str]]]:
    """The preview of a CSV upload kept in the session by _recipients_for_mode."""
    recipients: list[dict[str, str]] = payload["recipients"]
    preview = _preview_from_recipients(
        recipients=recipients, var_names=payload["var_names"], left_out=payload["left_out"]
    )
    return replace(preview, duplicates=payload["duplicates"]), recipients


def _group_select_choices() -> list[tuple[str, str]]:
    groups = FreeIPAGroup.all()
    choices: list[tuple[str, str]] = [("", "(Select a group)")]
    for g in sorted(groups, key=lambda g: g.cn.lower()):
        if g.cn:
            choices.append((g.cn, f"{g.cn} — {g.description}" if g.description else g.cn))
    return choices


def _user_select_choices() -> list[tuple[str, str]]:
    users = sorted(FreeIPAUser.all(), key=lambda user: user.username.lower())
    return [user_choice(user.username, user=user) for user in users if user.username]


def _parse_username_list(raw: str) -> list[str]:
    items = [s.strip() for s in raw.split(",")]
    out: list[str] = []
    for item in items:
        if item:
            out.append(item)
    return out


def _split_addresses(raw: str) -> list[str]:
    # Be liberal in what we accept here: users often paste addresses
    # separated by commas, whitespace/newlines, or semicolons.
    return [token for token in re.split(r"[,\s;]+", raw) if token]


def _parse_email_list(raw: str) -> list[str]:
    emails = _split_addresses(raw)
    for email in emails:
        validate_email(email)
    return emails


class _DirectoryGroupField(forms.ChoiceField):
    """Accepts any existing group, so a POST never has to list the whole directory to build choices."""

    @override
    def valid_value(self, value: str) -> bool:
        return FreeIPAGroup.get(value) is not None


class _DirectoryUsersField(forms.MultipleChoiceField):
    """Accepts any existing username; see _DirectoryGroupField."""

    @override
    def valid_value(self, value: str) -> bool:
        return FreeIPAUser.get(value) is not None


class SendMailForm(StyledForm):
    RECIPIENT_MODE_GROUP = "group"
    RECIPIENT_MODE_USERS = "users"
    RECIPIENT_MODE_CSV = "csv"
    RECIPIENT_MODE_MANUAL = "manual"

    recipient_mode = forms.ChoiceField(
        required=False,
        choices=[
            (RECIPIENT_MODE_GROUP, "Group"),
            (RECIPIENT_MODE_USERS, "Users"),
            (RECIPIENT_MODE_CSV, "CSV"),
            (RECIPIENT_MODE_MANUAL, "Manual"),
        ],
    )

    group_cn = _DirectoryGroupField(required=False, choices=[], widget=forms.Select(attrs={"class": "form-select"}))

    user_usernames = _DirectoryUsersField(
        required=False,
        choices=[],
        widget=forms.SelectMultiple(attrs={"class": "form-select alx-select2", "multiple": "multiple"}),
    )
    csv_file = forms.FileField(
        required=False,
        widget=forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".csv,text/csv"}),
    )

    manual_to = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "clara@example.com, alex@example.com",
            }
        ),
    )

    cc = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "cc1@example.com, cc2@example.com"}),
    )
    bcc = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "bcc1@example.com, bcc2@example.com"}),
    )
    reply_to = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "replies@example.com, support@example.com"}
        ),
    )

    email_template_id = forms.IntegerField(required=False)
    subject = forms.CharField(required=False, widget=forms.TextInput(attrs={"class": "form-control"}))
    html_content = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 12, "class": "form-control", "spellcheck": "true"}),
    )
    text_content = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 12, "class": "form-control", "spellcheck": "true"}),
    )

    invitation_action = forms.CharField(required=False, widget=forms.HiddenInput())
    invitation_org_id = forms.CharField(required=False, widget=forms.HiddenInput())

    extra_context_json = forms.CharField(required=False, widget=forms.HiddenInput())
    # Set by the page once the operator has confirmed a run above SEND_MAIL_CONFIRM_RECIPIENT_THRESHOLD.
    confirm_large_run = forms.BooleanField(required=False, widget=forms.HiddenInput())
    # Likewise, for a message without a subject.
    confirm_no_subject = forms.BooleanField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args, group_choices: list[tuple[str, str]] | None = None, **kwargs):
        user_choices: list[tuple[str, str]] | None = kwargs.pop("user_choices", None)
        super().__init__(*args, **kwargs)
        self.fields["group_cn"].choices = group_choices or [("", "(Select a group)")]
        self.fields["user_usernames"].choices = user_choices or []

    def clean_csv_file(self) -> UploadedFile | None:
        # Checked before the file is read into memory and parsed.
        csv_file: UploadedFile | None = self.cleaned_data["csv_file"]
        if csv_file is not None and csv_file.size > settings.SEND_MAIL_CSV_MAX_BYTES:
            limit_mb = settings.SEND_MAIL_CSV_MAX_BYTES / (1024 * 1024)
            raise forms.ValidationError(f"The CSV is too large: the limit is {limit_mb:g} MB.")
        return csv_file

    def clean_cc(self) -> list[str]:
        try:
            return _parse_email_list(self.cleaned_data["cc"])
        except Exception as e:
            raise forms.ValidationError(f"Invalid CC address list: {e}") from e

    def clean_bcc(self) -> list[str]:
        try:
            return _parse_email_list(self.cleaned_data["bcc"])
        except Exception as e:
            raise forms.ValidationError(f"Invalid BCC address list: {e}") from e

    def clean_reply_to(self) -> list[str]:
        try:
            return _parse_email_list(self.cleaned_data["reply_to"])
        except Exception as e:
            raise forms.ValidationError(f"Invalid Reply-To address list: {e}") from e

    def clean_manual_to(self) -> list[str]:
        # Not validated here: an address that can't be mailed leaves out only itself, and is named.
        return _split_addresses(self.cleaned_data["manual_to"])

    def clean_extra_context_json(self) -> dict[str, str]:
        raw = self.cleaned_data["extra_context_json"]
        if not raw:
            return {}

        try:
            parsed = json.loads(raw)
        except Exception as e:
            raise forms.ValidationError(f"Invalid extra context: {e}") from e

        if not isinstance(parsed, dict):
            raise forms.ValidationError("Invalid extra context: expected JSON object")

        out: dict[str, str] = {}
        for k, v in parsed.items():
            key = _normalize_identifier(str(k))
            out[key] = normalize_str(v)
        return out


def _send_org_claim_invitation(
    *,
    request: HttpRequest,
    form_data: dict[str, Any],
    actor_username: str,
    has_attachments: bool,
) -> str | None:
    """Queue the organization claim invitation Send Mail was opened for; returns why it wasn't, or None."""
    if has_attachments:
        return "Organization claim invitations can't include attachments."
    if form_data["recipient_mode"] != SendMailForm.RECIPIENT_MODE_MANUAL:
        return "Organization claim invitations require manual recipients."
    manual_to: list[str] = form_data["manual_to"]
    if len(manual_to) != 1:
        return "Organization claim invitations require exactly one recipient email."
    invitation_org_id: str = form_data["invitation_org_id"]
    if not invitation_org_id.isdigit():
        return "Organization claim invitation is missing organization context."
    if not actor_username:
        return "Unable to determine the acting username."

    if not charge_counter(
        group="rate_limit",
        scope="send_mail_account_invitation_org_claim",
        key_parts=[actor_username, invitation_org_id],
        limit=settings.ACCOUNT_INVITATION_RESEND_LIMIT,
        window_seconds=settings.ACCOUNT_INVITATION_RESEND_WINDOW_SECONDS,
        username=actor_username,
    ):
        return "Too many invitation send attempts. Try again shortly."

    # Same rule as the organization page's claim button: send-mail alone must not mint claim links.
    if not has_any_membership_permission(request.user):
        raise PermissionDenied
    organization = Organization.objects.filter(pk=int(invitation_org_id)).first()
    if organization is None:
        return "Selected organization was not found."
    if organization.status != Organization.Status.unclaimed:
        return "Only unclaimed organizations can be sent a claim invitation."

    result, _invitation = send_organization_claim_invitation(
        organization=organization,
        actor_username=actor_username,
        recipient_email=manual_to[0],
        cc=form_data["cc"] or None,
        bcc=form_data["bcc"] or None,
        reply_to=form_data["reply_to"] or None,
        now=timezone.now(),
    )
    if result == "queued":
        return None
    if result == "invalid_email":
        return "Invalid invitation recipient email address."
    if result == "conflict":
        return "An invitation already exists for this email and is linked to a different organization."
    if result == "config_error":
        return "Invitation email configuration error: PUBLIC_BASE_URL must be configured to build invitation links."
    return "Failed to queue the organization claim invitation email."


def _preview_for_users(
    usernames: list[str],
    *,
    log_extra: dict[str, str],
) -> tuple[RecipientPreview, list[dict[str, str]]]:
    """Recipients for FreeIPA users; those without a deliverable email are left out and logged.

    *log_extra* says which recipient mode (and group) the usernames came from.
    """
    FreeIPAUser.warm_user_cache(usernames)
    recipients: list[dict[str, str]] = []
    left_out: list[LeftOut] = []
    for username in usernames:
        user = try_get_user(username, respect_privacy=False)
        ctx = user_email_context(username=username, user=user) if user is not None else None
        if ctx is None or not _is_deliverable(ctx["email"]):
            left_out.append({"row": None, "username": username, "address": "" if ctx is None else ctx["email"]})
            continue
        recipients.append(ctx)

    preview = _preview_from_recipients(recipients=recipients, var_names=_USER_VAR_NAMES, left_out=left_out)
    if left_out:
        logger.warning(
            "Send-mail preview skipped recipients with missing deliverable email",
            extra={
                "event": "astra.send_mail.recipients.skipped",
                "component": "send_mail",
                "outcome": "warning",
                **log_extra,
                "skipped_count": len(left_out),
                "skipped_usernames": [entry["username"] for entry in left_out[:20]],
            },
        )
    return preview, recipients


def _recipients_for_mode(
    request: HttpRequest,
    *,
    recipient_mode: str,
    group_cn: str = "",
    usernames: list[str] | None = None,
    manual_to: list[str] | None = None,
    csv_file: UploadedFile | None = None,
    extra_context: dict[str, str],
) -> tuple[RecipientPreview, list[dict[str, str]]]:
    """Resolve one recipient mode's recipients; raises ValueError saying what the operator has to fix.

    A CSV upload is kept in the session so later requests can reuse it without the file. The first
    recipient's context is remembered so template previews render as the emails will.
    """
    if recipient_mode == SendMailForm.RECIPIENT_MODE_GROUP:
        if not group_cn:
            raise ValueError("Select a group.")
        group = FreeIPAGroup.get(group_cn)
        if group is None:
            raise ValueError("Group not found.")
        preview, recipients = _preview_for_users(
            sorted(group.member_usernames_recursive(), key=str.lower),
            log_extra={"recipient_mode": recipient_mode, "group_cn": group_cn},
        )
    elif recipient_mode == SendMailForm.RECIPIENT_MODE_USERS:
        cleaned_usernames = [username.strip() for username in usernames or [] if username.strip()]
        if not cleaned_usernames:
            raise ValueError("Select one or more users.")
        preview, recipients = _preview_for_users(cleaned_usernames, log_extra={"recipient_mode": recipient_mode})
    elif recipient_mode == SendMailForm.RECIPIENT_MODE_MANUAL:
        if not manual_to:
            raise ValueError("Add one or more recipient email addresses.")
        recipients = []
        left_out: list[LeftOut] = []
        for email in manual_to:
            if _is_deliverable(email):
                recipients.append({**dict.fromkeys(_USER_VAR_NAMES, ""), "email": email})
            else:
                left_out.append({"row": None, "username": None, "address": email})
        preview = _preview_from_recipients(recipients=recipients, var_names=_USER_VAR_NAMES, left_out=left_out)
    elif recipient_mode == SendMailForm.RECIPIENT_MODE_CSV:
        if csv_file is not None:
            preview, recipients, var_names = _parse_csv_upload(csv_file)
            request.session[_CSV_SESSION_KEY] = {
                "var_names": var_names,
                "recipients": recipients,
                "left_out": preview.left_out,
                "duplicates": preview.duplicates,
            }
        else:
            payload = request.session.get(_CSV_SESSION_KEY)
            if payload is None:
                raise ValueError("Upload a CSV.")
            preview, recipients = _preview_from_csv_session_payload(payload)
    else:
        raise ValueError("Choose Group, Users, CSV, or Manual recipients.")

    # The system variables are listed so operators can use them; sending merges them anyway.
    preview, recipients = _apply_extra_context(
        preview=preview,
        recipients=recipients,
        extra_context={**{k: v for k, v in extra_context.items() if v}, **system_email_context()},
    )
    request.session[_PREVIEW_CONTEXT_SESSION_KEY] = preview.first_context
    variables = {name for name, _example in preview.variables} | extra_context.keys()
    request.session[_VARIABLES_SESSION_KEY] = {
        name: sum(1 for recipient in recipients if not str(recipient.get(name, "")).strip()) for name in variables
    }
    return preview, recipients


def _check_send_mail_message(request: HttpRequest, *, subject: str, html_content: str, text_content: str) -> EmailCheck:
    return check_email_template(
        subject=subject,
        html_content=html_content,
        text_content=text_content,
        empty_counts=request.session.get(_VARIABLES_SESSION_KEY, {}),
    )


def _render_send_mail_preview(
    *,
    subject: str,
    html_content: str,
    text_content: str,
    context: dict[str, str],
) -> dict[str, str]:
    rendered_preview = {"subject": "", "html": "", "text": ""}
    if not context:
        return rendered_preview

    try:
        rendered_preview.update(
            render_templated_email_preview(
                subject=subject,
                html_content=html_content,
                text_content=text_content,
                context=context,
            )
        )
    except ValueError:
        return rendered_preview

    return rendered_preview


# Fields the page drives from its own controls, posted as hidden inputs with these DOM ids.
_SEND_MAIL_CONTROL_FIELD_IDS = {
    "recipient_mode": "send-mail-recipient-mode",
}


def _serialize_send_mail_field(bound_field: forms.BoundField) -> dict[str, object]:
    payload = form_field_payload(bound_field)
    payload["attrs"].pop("id", None)
    control_id = _SEND_MAIL_CONTROL_FIELD_IDS.get(bound_field.name)
    if control_id is not None:
        payload.pop("options", None)
        payload |= {"widget": "hidden", "id": control_id}
    elif "options" in payload:
        payload["options"] = [option for option in payload["options"] if option["value"].strip()]
    return payload


def _serialize_recipient_preview(*, preview: RecipientPreview | None) -> dict[str, object]:
    if preview is None:
        preview = RecipientPreview(variables=[], recipient_count=0, first_context={})

    return {
        "variables": [
            {"name": variable_name, "example": example}
            for variable_name, example in preview.variables
        ],
        "recipient_count": preview.recipient_count,
        "first_context": preview.first_context,
        "left_out": preview.left_out,
        "duplicates": preview.duplicates,
        "recipients": preview.listing,
    }


def _serialize_mail_attachment(attachment: MailAttachment) -> dict[str, object]:
    return {"token": attachment.to_token(), "name": attachment.name, "size": attachment.size}


def _available_mail_attachments(tokens: list[str]) -> tuple[list[MailAttachment], str]:
    """Return the referenced files that can be attached, and why the others can't ("" when all can).

    Files are uploaded beforehand (send_mail_attachments_upload); limits are checked
    again here since references can be combined freely. Sending is refused on any
    problem rather than going out without a file the operator expects to be attached.
    """
    try:
        attachments = mail_attachments_from_tokens(tokens)
        validate_mail_attachments(attachments)
    except ValueError as error:
        return [], str(error)
    # References are re-signed on every render, so one can outlive an upload the
    # daily cleanup already removed.
    available = [attachment for attachment in attachments if default_storage.exists(attachment.key)]
    if len(available) != len(attachments):
        missing = ", ".join(attachment.name for attachment in attachments if attachment not in available)
        return available, f"{missing} is no longer available. Please attach it again."
    return attachments, ""


@json_get_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def send_mail_detail_api(request: HttpRequest) -> JsonResponse:
    """The send-mail page's starting state, prefilled from the page's own query string."""
    group_choices = _group_select_choices()
    user_choices = _user_select_choices()

    # Prefill problems the page reports without refusing to load. Recipient and attachment
    # problems carry the same message their POST endpoints answer with.
    load_errors: list[dict[str, str]] = []
    preview: RecipientPreview | None = None
    initial: dict[str, object] = {}
    selected_recipient_mode = ""
    extra_context = _extra_context_from_query(request.GET)
    action_status = normalize_str(request.GET.get("action_status")).lower()

    template_key = normalize_str(request.GET.get("template"))
    selected_template: EmailTemplate | None = None
    subject, html_content, text_content = _STARTER_SUBJECT, _STARTER_HTML, _STARTER_TEXT
    if template_key:
        if template_key.isdigit():
            selected_template = sendable_email_templates().filter(pk=int(template_key)).first()
        if selected_template is None:
            selected_template = sendable_email_templates().filter(name=template_key).first()

        if selected_template is None:
            load_errors.append({"code": "template_not_found", "value": template_key})
        else:
            initial["email_template_id"] = selected_template.pk
            subject = selected_template.subject
            html_content = selected_template.html_content
            text_content = selected_template.content
    initial |= {"subject": subject, "html_content": html_content, "text_content": text_content}

    prefill_type = normalize_str(request.GET.get("type")).lower()
    to_raw = normalize_str(request.GET.get("to"))
    prefill_usernames: list[str] = []
    if prefill_type == "csv":
        selected_recipient_mode = SendMailForm.RECIPIENT_MODE_CSV
    elif to_raw:
        if prefill_type == "group":
            selected_recipient_mode = SendMailForm.RECIPIENT_MODE_GROUP
            initial["group_cn"] = to_raw
        elif prefill_type == "manual":
            selected_recipient_mode = SendMailForm.RECIPIENT_MODE_MANUAL
            initial["manual_to"] = to_raw
        elif prefill_type == "users":
            selected_recipient_mode = SendMailForm.RECIPIENT_MODE_USERS
            prefill_usernames = _parse_username_list(to_raw)
            initial["user_usernames"] = prefill_usernames
    if selected_recipient_mode:
        initial["recipient_mode"] = selected_recipient_mode

    cc_raw = normalize_str(request.GET.get("cc"))
    if cc_raw:
        initial["cc"] = cc_raw

    bcc_raw = normalize_str(request.GET.get("bcc"))
    if bcc_raw:
        initial["bcc"] = bcc_raw

    reply_to_raw = normalize_str(request.GET.get("reply_to"))
    if reply_to_raw:
        initial["reply_to"] = reply_to_raw

    invitation_action = normalize_str(request.GET.get("invitation_action")).lower()
    if invitation_action:
        initial["invitation_action"] = invitation_action

    invitation_org_id = normalize_str(request.GET.get("invitation_org_id"))
    if invitation_org_id:
        initial["invitation_org_id"] = invitation_org_id

    if extra_context:
        initial["extra_context_json"] = json.dumps(extra_context)

    form = SendMailForm(initial=initial, group_choices=group_choices, user_choices=user_choices)

    if selected_recipient_mode:
        try:
            manual_to = _split_addresses(to_raw) if selected_recipient_mode == SendMailForm.RECIPIENT_MODE_MANUAL else None
            preview, _recipients = _recipients_for_mode(
                request,
                recipient_mode=selected_recipient_mode,
                group_cn=to_raw,
                usernames=prefill_usernames,
                manual_to=manual_to,
                extra_context=extra_context,
            )
        except ValueError as error:
            load_errors.append({"code": "recipients", "value": str(error)})

    rendered_preview = _render_send_mail_preview(
        subject=subject,
        html_content=html_content,
        text_content=text_content,
        context=preview.first_context if preview else {},
    )
    check = (
        _check_send_mail_message(request, subject=subject, html_content=html_content, text_content=text_content)
        if preview
        else None
    )

    attachments, attachment_error = _available_mail_attachments(request.GET.getlist("attachment"))
    if attachment_error:
        load_errors.append({"code": "attachments", "value": attachment_error})

    return JsonResponse(
        {
            "selected_recipient_mode": selected_recipient_mode,
            "action_status": action_status,
            "has_saved_csv_recipients": bool(request.session.get(_CSV_SESSION_KEY)),
            "confirm_recipient_threshold": settings.SEND_MAIL_CONFIRM_RECIPIENT_THRESHOLD,
            "templates": [
                {"id": template.pk, "name": template.name}
                for template in _send_mail_templates(recipient_mode=selected_recipient_mode)
            ],
            "form": form_payload(form, _serialize_send_mail_field),
            "recipient_preview": _serialize_recipient_preview(preview=preview),
            "compose": {
                "selected_template_id": selected_template.pk if selected_template else None,
                "preview": rendered_preview,
                "check": check,
            },
            "attachments": [_serialize_mail_attachment(attachment) for attachment in attachments],
            "load_errors": load_errors,
        }
    )


def _send_mail_templates(*, recipient_mode: str) -> list[EmailTemplate]:
    templates_qs = sendable_email_templates()
    if recipient_mode == SendMailForm.RECIPIENT_MODE_CSV:
        templates_qs = templates_qs.exclude(name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME)
    return list(templates_qs)


@require_safe
@page_permission_required_any({ASTRA_ADD_SEND_MAIL})
def send_mail(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "core/send_mail_shell.html",
        {"email_template_save_url_template": url_template("api-email-template-edit", template_id="template_id")},
    )


def _bound_send_mail_form(request: HttpRequest) -> SendMailForm:
    return SendMailForm(request.POST, request.FILES)


def _recipients_from_form(request: HttpRequest, form_data: dict[str, Any]) -> tuple[RecipientPreview, list[dict[str, str]]]:
    return _recipients_for_mode(
        request,
        recipient_mode=form_data["recipient_mode"],
        group_cn=form_data["group_cn"],
        usernames=form_data["user_usernames"],
        manual_to=form_data["manual_to"],
        csv_file=form_data["csv_file"],
        extra_context=form_data["extra_context_json"],
    )


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def send_mail_recipients_api(request: HttpRequest) -> JsonResponse:
    form = _bound_send_mail_form(request)
    if not form.is_valid():
        return form_errors_response(form)
    try:
        preview, _recipients = _recipients_from_form(request, form.cleaned_data)
    except ValueError as error:
        return json_error(str(error), status=400)
    return JsonResponse({"ok": True, "recipient_preview": _serialize_recipient_preview(preview=preview)})


def _is_note_recipient(recipient: dict[str, str], target: tuple[str, str]) -> bool:
    """Whether *recipient* is the (Send Mail type, to) a membership request's custom email goes to."""
    mode, to = target
    if mode == SendMailForm.RECIPIENT_MODE_USERS:
        return recipient.get("username") == to
    return recipient["email"].lower() == to.lower()


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def send_mail_send_api(request: HttpRequest) -> JsonResponse:
    form = _bound_send_mail_form(request)
    if not form.is_valid():
        return form_errors_response(form)
    form_data = form.cleaned_data

    if (
        form_data["recipient_mode"] == SendMailForm.RECIPIENT_MODE_CSV
        and form_data["email_template_id"]
        and EmailTemplate.objects.filter(
            pk=form_data["email_template_id"],
            name=settings.ORG_CLAIM_INVITATION_EMAIL_TEMPLATE_NAME,
        ).exists()
    ):
        return json_error("The organization claim template cannot be used with CSV recipients.", status=400)

    try:
        _preview, recipients = _recipients_from_form(request, form_data)
    except ValueError as error:
        return json_error(str(error), status=400)
    if not recipients:
        return json_error("No recipients to send to.", status=400)

    # Rendered per recipient by the mail runner shared with credential mail, so refused here, as a save would.
    try:
        validate_email_template_sources(
            name="",
            subject=form_data["subject"],
            html_content=form_data["html_content"],
            text_content=form_data["text_content"],
        )
    except ValueError as error:
        return json_error(str(error), status=400)

    attachments, attachment_error = _available_mail_attachments(request.POST.getlist("attachment"))
    if attachment_error:
        return json_error(attachment_error, status=400)

    if form_data["invitation_action"] == "org_claim":
        invitation_error = _send_org_claim_invitation(
            request=request,
            form_data=form_data,
            actor_username=get_username(request),
            has_attachments=bool(attachments),
        )
        if invitation_error is not None:
            return json_error(invitation_error, status=400)
        return JsonResponse({"ok": True, "sent": 1})

    raw_request_id = normalize_str(form_data["extra_context_json"].get("membership_request_id"))
    # The id is client-supplied context, so notes need the same permission as the committee's own
    # notes and are only added to mail that reaches the request's target.
    membership_request = None
    if raw_request_id.isdigit() and membership_review_permissions(request.user)["membership_can_write"]:
        membership_request = MembershipRequest.objects.filter(pk=int(raw_request_id)).first()
    note_recipient = custom_email_recipient_for_request(membership_request) if membership_request else None

    # Sent from Send Mail after a membership decision (see send_mail_url's action_status).
    action_status = normalize_str(request.POST.get("action_status")).lower()
    email_kind = ""
    if action_status in {"approved", "accepted"}:
        email_kind = "approved"
    elif action_status == "rejected":
        email_kind = "rejected"
    elif action_status in {"rfi", "on_hold"}:
        email_kind = "rfi"
    elif membership_request is not None:
        email_kind = "custom"

    subject = form_data["subject"]
    html_content = form_data["html_content"]
    text_content = form_data["text_content"]
    cc = form_data["cc"]
    bcc = form_data["bcc"]
    reply_to = form_data["reply_to"]

    deliverable = [recipient for recipient in recipients if recipient.get("email")]
    skipped = len(recipients) - len(deliverable)
    actor = get_username(request)

    # Checked last, so runs refused above don't use up the sender's budget.
    if len(deliverable) > settings.SEND_MAIL_CONFIRM_RECIPIENT_THRESHOLD and not form_data["confirm_large_run"]:
        return json_error(f"Confirm sending to {len(deliverable)} recipients to continue.", status=400)
    if not subject and not form_data["confirm_no_subject"]:
        return json_error("Confirm sending without a subject to continue.", status=400)
    # Also enforced by the database; checked here first so a refused double submit leaves no attachments behind.
    running = mail_runs.read(scope=actor, kind=MailRunKind.send_mail)
    if running is not None and running.state == "running":
        return json_error("Your previous send is still in progress.", status=409)
    if not charge_counter(
        group="rate_limit",
        scope="send_mail_run",
        key_parts=[actor],
        limit=settings.SEND_MAIL_RUN_LIMIT,
        window_seconds=settings.SEND_MAIL_RUN_WINDOW_SECONDS,
        username=actor,
    ):
        return json_error("Too many send runs. Try again later.", status=429)

    logger.info(
        "Send-mail run queued",
        extra={
            "event": "astra.send_mail.run",
            "component": "send_mail",
            "outcome": "success",
            "actor": actor,
            "recipient_mode": form_data["recipient_mode"],
            "group_cn": form_data["group_cn"],
            "recipient_count": len(deliverable),
            "skipped_count": skipped,
            "template_id": form_data["email_template_id"],
            "subject": subject,
            "reply_to": reply_to,
            "attachment_names": [attachment.name for attachment in attachments],
        },
    )

    # Copied into post_office once; every email in the run links to the same rows.
    post_office_attachments = create_post_office_attachments(attachments)
    discard_uploaded_mail_attachments(attachments)

    rows = [
        {
            "context": recipient,
            "note": note_recipient is not None
            and bool(recipient.get("email"))
            and _is_note_recipient(recipient, note_recipient),
        }
        for recipient in recipients
    ]

    try:
        # Rendering one email per recipient takes minutes for a large list, so the runner
        # does it off the request and the page follows its progress. Recipients without an
        # address are rows too, so the totals cover everyone the list named.
        mail_runs.start(
            kind=MailRunKind.send_mail,
            scope=actor,
            actor=actor,
            spec={
                "subject": subject,
                "html_content": html_content,
                "text_content": text_content,
                "cc": cc,
                "bcc": bcc,
                "reply_to": reply_to,
                "attachment_ids": [attachment.pk for attachment in post_office_attachments],
                "membership_request_id": membership_request.pk if membership_request is not None else None,
                "email_kind": email_kind,
            },
            recipients=rows,
        )
    except MailRunActive:
        # Lost a race with a concurrent submit; the pre-check above covers the usual double click.
        return json_error("Your previous send is still in progress.", status=409)
    if deliverable:
        request.session.pop(_CSV_SESSION_KEY, None)
        request.session.pop(_PREVIEW_CONTEXT_SESSION_KEY, None)
        request.session.pop(_VARIABLES_SESSION_KEY, None)
    payload: dict[str, object] = {"ok": True, "sent": len(deliverable)}
    # So the page can say which request's target was just told, when the email reaches them.
    if membership_request is not None and any(row["note"] for row in rows):
        payload["membership_request"] = {
            "id": membership_request.pk,
            "status": membership_request.status,
            "target": membership_request.requested_username or membership_request.organization_display_name,
        }
    return JsonResponse(payload)


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def send_mail_attachments_upload(request: HttpRequest) -> JsonResponse:
    """Store picked files right away, so the page can keep adding more."""
    try:
        attached = mail_attachments_from_tokens(request.POST.getlist("attachment"))
        stored = store_uploaded_mail_attachments(request.FILES.getlist("files"), attached=attached)
    except ValueError as error:
        return json_error(str(error), status=400)
    return JsonResponse({"ok": True, "attachments": [_serialize_mail_attachment(attachment) for attachment in stored]})


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def send_mail_render_preview(request: HttpRequest) -> JsonResponse:
    context = request.session.get(_PREVIEW_CONTEXT_SESSION_KEY)
    if not context:
        return json_error("Load recipients first.", status=400)
    return render_templated_email_preview_response(
        request=request,
        context=context,
        check=lambda **sources: _check_send_mail_message(request, **sources),
    )
