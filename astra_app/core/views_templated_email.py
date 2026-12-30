import difflib
from typing import Any, override

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_safe
from post_office.models import EmailTemplate

from core.form_payloads import form_errors_response, form_payload
from core.forms_base import StyledForm
from core.middleware_admin_log import get_or_create_shadow_user_id
from core.models import Election, MembershipType
from core.permissions import (
    ASTRA_ADD_ELECTION,
    ASTRA_ADD_SEND_MAIL,
    ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE,
    json_permission_required,
    json_permission_required_any,
    page_permission_required_any,
)
from core.templated_email import (
    EMAIL_LAYOUT_CHILD_HTML,
    candidate_template,
    extends_template,
    locked_email_template_names,
    placeholder_context_from_sources,
    render_templated_email_preview,
    render_templated_email_preview_response,
    validate_election_email_html,
    validate_email_subject,
    validate_email_template_sources,
)
from core.text import normalize_str
from core.views_utils import json_error, json_get_only, json_post_only, url_template


def _moves_on(request: HttpRequest) -> bool:
    """Whether the caller leaves its page afterwards, so the next page has to say what was done.

    The editor posts `announce`; compose cards and the template list stay and say it themselves.
    """
    return request.POST.get("announce") == "1"


def _preview_and_variables(
    *, form: EmailTemplateManageForm
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Compute rendered preview + available variables from the editor's initial state."""

    # Empty for a new template, else the template's own fields.
    subject = form.initial.get("subject", "")
    html_content = form.initial.get("html_content", "")
    text_content = form.initial.get("text_content", "")

    ctx = placeholder_context_from_sources(subject, html_content, text_content)
    available_variables = list(ctx.items())
    rendered_preview = {"html": "", "text": "", "subject": ""}
    try:
        rendered_preview.update(
            render_templated_email_preview(
                subject=subject,
                html_content=html_content,
                text_content=text_content,
                context=ctx,
            )
        )
    except ValueError:
        pass
    return rendered_preview, available_variables

_MANAGE_TEMPLATE_PERMISSIONS: frozenset[str] = frozenset({ASTRA_ADD_ELECTION, ASTRA_ADD_SEND_MAIL})


def _audited_fields(template: EmailTemplate) -> dict[str, str]:
    return {
        "name": template.name,
        "description": template.description or "",
        "subject": template.subject or "",
        "content": template.content or "",
        "html_content": template.html_content or "",
    }


def _audit_template_change(
    request: HttpRequest, template: EmailTemplate, action_flag: int, *, before: dict[str, str], after: dict[str, str]
) -> None:
    """Record who changed which template and how, as a Django admin history entry.

    Template edits can leak every link and credential the template renders, and without a
    record an edit could be reverted unseen. The message holds a diff of each changed field.
    """
    message = "\n".join(
        line
        for field, new_value in after.items()
        if before[field] != new_value
        for line in (
            f"{field}:",
            *difflib.unified_diff(before[field].splitlines(), new_value.splitlines(), lineterm="", n=0),
        )
        if not line.startswith(("---", "+++", "@@"))
    )
    user = request.user
    user_id = get_or_create_shadow_user_id(
        user.get_username(), is_staff=user.is_staff, is_superuser=user.is_superuser
    )
    if user_id is None:
        raise RuntimeError("Cannot record the template change: no audit user.")
    LogEntry.objects.log_actions(user_id, [template], action_flag, message)


# Sent to voters, and what an election's email falls back to.
_ELECTION_EMAIL_TEMPLATE_NAMES = frozenset(
    {
        settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME,
        settings.ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME,
        settings.ELECTION_VOTING_REMINDER_EMAIL_TEMPLATE_NAME,
        settings.ELECTION_CONCLUDED_EMAIL_TEMPLATE_NAME,
    }
)


class EmailTemplateManageForm(StyledForm):
    name = forms.CharField(required=True, widget=forms.TextInput(attrs={"class": "form-control"}))
    description = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    subject = forms.CharField(required=False, widget=forms.TextInput(attrs={"class": "form-control"}))
    html_content = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 12, "class": "form-control", "spellcheck": "true"}),
    )
    text_content = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 12, "class": "form-control", "spellcheck": "true"}),
    )

    def clean_subject(self) -> str:
        subject = self.cleaned_data["subject"]
        try:
            return validate_email_subject(subject)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    @override
    def clean(self) -> dict[str, Any]:
        cleaned_data = super().clean()
        if self.errors:
            return cleaned_data
        try:
            validate_email_template_sources(
                name=cleaned_data["name"],
                subject=cleaned_data["subject"],
                html_content=cleaned_data["html_content"],
                text_content=cleaned_data["text_content"],
            )
            # Every voter is sent these, and an election's email falls back to them.
            if cleaned_data["name"] in _ELECTION_EMAIL_TEMPLATE_NAMES:
                validate_election_email_html(cleaned_data["html_content"])
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        self._validate_election_emails_extending(cleaned_data["name"], cleaned_data["html_content"])
        return cleaned_data

    @staticmethod
    def _validate_election_emails_extending(name: str, html_content: str) -> None:
        """Refuse a template that would make an election email report who has opened it.

        Election emails extend other templates, and were checked only against what those were when
        saved or started: a parent edited afterwards would reach every voter.
        """
        extending = [
            (f'the "{template_name}" template', html)
            for template_name, html in EmailTemplate.objects.filter(
                name__in=_ELECTION_EMAIL_TEMPLATE_NAMES - {name}
            ).values_list("name", "html_content")
        ]
        extending += [
            (f'the email of the "{election_name}" election', html)
            for election_name, html in Election.objects.filter(voting_email_html__icontains="extends").values_list(
                "name", "voting_email_html"
            )
        ]
        with candidate_template(name, html_content):
            for label, html in extending:
                if not extends_template(html, name):
                    continue
                try:
                    validate_election_email_html(html)
                except ValueError as exc:
                    raise ValidationError(f"This template would break {label}: {exc}") from exc


@json_get_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_template_editor_api(request: HttpRequest, template_id: int | None = None) -> JsonResponse:
    """The template editor's starting state: a new template (no template_id) or an existing one."""
    template = EmailTemplate.objects.filter(pk=template_id).first() if template_id is not None else None
    if template_id is not None and template is None:
        return json_error("Template not found.", status=404)

    protected_names = locked_email_template_names()
    is_locked = template is not None and template.name in protected_names
    form = EmailTemplateManageForm(
        initial={"html_content": EMAIL_LAYOUT_CHILD_HTML}
        if template is None
        else {
            "name": template.name,
            "description": template.description,
            "subject": template.subject,
            "text_content": template.content,
            "html_content": template.html_content,
        }
    )
    if is_locked:
        form.fields["name"].disabled = True

    rendered_preview, available_variables = _preview_and_variables(form=form)
    return JsonResponse({
        "mode": "create" if template is None else "edit",
        "template": None
        if template is None
        else {
            "id": template.pk,
            "name": template.name,
            "description": template.description or "",
            "is_locked": is_locked,
        },
        "can_edit_system_templates": request.user.has_perm(ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE),
        "system_template_names": sorted(protected_names),
        "form": form_payload(form),
        "compose": {
            "selected_template_id": None if template is None else template.pk,
            "template_options": []
            if template is None
            else [
                {
                    "id": template.pk,
                    "name": template.name,
                }
            ],
            "available_variables": [
                {
                    "name": variable_name,
                    "example": example,
                }
                for variable_name, example in available_variables
            ],
            "preview": {
                "subject": rendered_preview["subject"],
                "html": rendered_preview["html"],
                "text": rendered_preview["text"],
            },
        },
    })


@require_safe
@page_permission_required_any({ASTRA_ADD_SEND_MAIL})
def email_templates(request: HttpRequest):
    return render(
        request,
        "core/email_templates.html",
        {
            "email_templates_api_url": reverse("api-email-templates-detail"),
            "email_template_create_url": reverse("email-template-create"),
            "email_template_edit_url_template": url_template("email-template-edit", template_id="template_id"),
            "email_template_delete_url_template": url_template("api-email-template-delete", template_id="template_id"),
        },
    )


@require_safe
@page_permission_required_any({ASTRA_ADD_SEND_MAIL})
def email_template_edit(request: HttpRequest, template_id: int | None = None):
    is_create = template_id is None
    template_name = "" if is_create else get_object_or_404(EmailTemplate, pk=template_id).name
    template_kwargs = {} if is_create else {"template_id": template_id}

    return render(
        request,
        "core/email_template_edit.html",
        {
            "is_create": is_create,
            "template_name": template_name,
            "email_template_list_url": reverse("email-templates"),
            "email_template_edit_url_template": url_template("email-template-edit", template_id="template_id"),
            "email_template_editor_api_url": reverse(
                "api-email-template-editor-new" if is_create else "api-email-template-editor", kwargs=template_kwargs
            ),
            "email_template_submit_url": reverse(
                "api-email-template-create" if is_create else "api-email-template-edit", kwargs=template_kwargs
            ),
            "email_template_create_url": reverse("api-email-template-create"),
            "email_template_preview_url": reverse("api-email-template-render-preview"),
            "email_template_delete_url": None
            if is_create
            else reverse("api-email-template-delete", kwargs=template_kwargs),
        },
    )


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_template_edit_api(request: HttpRequest, template_id: int | None = None) -> JsonResponse:
    """Create a template (no template_id) or update one: the single save path for the editor and compose cards."""
    template = EmailTemplate.objects.filter(pk=template_id).first() if template_id is not None else None
    if template_id is not None and template is None:
        return json_error("Template not found.", status=404)

    # Checked before validation so a refused user learns nothing about the template. The posted
    # name counts too: renaming onto a system name would take the system template's place.
    posted_name = normalize_str(request.POST.get("name"))
    protected_names = locked_email_template_names()
    is_locked = template is not None and template.name in protected_names
    if (is_locked or posted_name in protected_names) and not request.user.has_perm(
        ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE
    ):
        return json_error("Editing system email templates needs the system email template permission.", status=403)

    data = request.POST.copy()
    if template is not None:
        # A compose card's Save posts only the content; the template keeps its name and description.
        data.setdefault("name", template.name)
        data.setdefault("description", template.description)
    form = EmailTemplateManageForm(data)
    if is_locked:
        # A locked template may still be edited, but its identity (name) is fixed by config.
        form.fields["name"].disabled = True
        form.fields["name"].initial = template.name
    if not form.is_valid():
        return form_errors_response(form)

    name = form.cleaned_data["name"]
    same_name = EmailTemplate.objects.filter(name=name)
    if template is not None:
        same_name = same_name.exclude(pk=template.pk)
    if is_locked and posted_name and posted_name != template.name:
        form.add_error(
            "name",
            "This template is referenced by the app configuration and cannot be renamed."
            " Update settings (or switch to a different template) first.",
        )
    elif same_name.exists():
        form.add_error("name", "A template with this name already exists.")
    if form.errors:
        return form_errors_response(form)

    template = template or EmailTemplate()
    before = _audited_fields(template)
    template.name = name
    template.description = form.cleaned_data["description"]
    template.subject = form.cleaned_data["subject"]
    template.content = form.cleaned_data["text_content"]
    template.html_content = form.cleaned_data["html_content"]
    is_new = template.pk is None
    with transaction.atomic():
        template.save()
        _audit_template_change(
            request, template, ADDITION if is_new else CHANGE, before=before, after=_audited_fields(template)
        )
    if is_new and _moves_on(request):
        messages.success(request, f"Template {template.name} created.")
    return JsonResponse({"ok": True, "id": template.pk, "name": template.name})


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_template_delete_api(request: HttpRequest, template_id: int) -> JsonResponse:
    template = EmailTemplate.objects.filter(pk=template_id).first()
    if template is None:
        return json_error("Template not found.", status=404)

    if template.name in locked_email_template_names():
        return json_error(
            "This template is referenced by the app configuration or a membership type and cannot be"
            " deleted. Update settings (or switch to a different template) first.",
            status=400,
        )

    try:
        with transaction.atomic():
            # Logged first: delete() clears the pk the entry points at.
            _audit_template_change(
                request, template, DELETION, before=_audited_fields(template), after=_audited_fields(EmailTemplate())
            )
            template.delete()
    except ProtectedError:
        return json_error("This template is in use and cannot be deleted.", status=400)
    if _moves_on(request):
        messages.success(request, f"Deleted template: {template.name}.")
    return JsonResponse({"ok": True})


@json_get_only
@json_permission_required_any(_MANAGE_TEMPLATE_PERMISSIONS)
def email_templates_detail_api(request: HttpRequest) -> JsonResponse:
    locked_names = locked_email_template_names()
    return JsonResponse(
        {
            "templates": [
                {
                    "id": template.pk,
                    "name": template.name,
                    "description": template.description or "",
                    "is_locked": template.name in locked_names,
                }
                for template in EmailTemplate.objects.order_by("name")
            ]
        }
    )


def _template_uses(template: EmailTemplate, user: object) -> dict[str, object]:
    """Who relies on the template, for the question asked before it is overwritten."""
    protected = template.name in locked_email_template_names()
    # The decisions whose standard mail Send Mail opens; the rest are only known to be Astra's own.
    purposes = {
        settings.MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME: "approved",
        settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME: "renewal_approved",
        settings.ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME: "renewal_approved",
        settings.MEMBERSHIP_REQUEST_REJECTED_EMAIL_TEMPLATE_NAME: "rejected",
        settings.MEMBERSHIP_REQUEST_RFI_EMAIL_TEMPLATE_NAME: "rfi",
    }
    return {
        "protected": protected,
        "can_change": not protected or user.has_perm(ASTRA_CHANGE_SYSTEM_EMAIL_TEMPLATE),
        "membership_types": list(
            MembershipType.objects.filter(acceptance_template=template).order_by("name").values_list("name", flat=True)
        ),
        "purpose": purposes.get(template.name),
    }


@json_get_only
@json_permission_required_any(_MANAGE_TEMPLATE_PERMISSIONS)
def email_template_content_api(request: HttpRequest, template_id: int) -> JsonResponse:
    """Content a compose card loads when the operator picks a template, and before it saves over one."""
    template = get_object_or_404(EmailTemplate, pk=template_id)
    return JsonResponse(
        {
            "subject": template.subject,
            "html_content": template.html_content,
            "text_content": template.content,
            "uses": _template_uses(template, request.user),
        }
    )


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_template_render_preview(request: HttpRequest) -> JsonResponse:
    return render_templated_email_preview_response(request=request, context={})
