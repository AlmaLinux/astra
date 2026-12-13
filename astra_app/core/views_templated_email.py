from typing import Any, override

from django import forms
from django.contrib.auth.decorators import permission_required
from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse, reverse_lazy
from django.views.decorators.http import require_safe
from post_office.models import EmailTemplate

from core.form_payloads import form_errors_response, form_payload
from core.forms_base import StyledForm
from core.permissions import (
    ASTRA_ADD_ELECTION,
    ASTRA_ADD_SEND_MAIL,
    json_permission_required,
    json_permission_required_any,
)
from core.templated_email import (
    EMAIL_LAYOUT_CHILD_HTML,
    locked_email_template_names,
    placeholder_context_from_sources,
    render_templated_email_preview,
    render_templated_email_preview_response,
    validate_email_subject,
    validate_email_template_sources,
)
from core.views_utils import json_error, json_get_only, json_post_only, url_template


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
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        return cleaned_data


@json_get_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_template_editor_api(request: HttpRequest, template_id: int | None = None) -> JsonResponse:
    """The template editor's starting state: a new template (no template_id) or an existing one."""
    template = EmailTemplate.objects.filter(pk=template_id).first() if template_id is not None else None
    if template_id is not None and template is None:
        return json_error("Template not found.", status=404)

    is_locked = template is not None and template.name in locked_email_template_names()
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
@permission_required(ASTRA_ADD_SEND_MAIL, login_url=reverse_lazy("users"))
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
@permission_required(ASTRA_ADD_SEND_MAIL, login_url=reverse_lazy("users"))
def email_template_edit(request: HttpRequest, template_id: int | None = None):
    is_create = template_id is None
    if not is_create:
        get_object_or_404(EmailTemplate, pk=template_id)
    template_kwargs = {} if is_create else {"template_id": template_id}

    return render(
        request,
        "core/email_template_edit.html",
        {
            "is_create": is_create,
            "email_template_list_url": reverse("email-templates"),
            "email_template_edit_url_template": url_template("email-template-edit", template_id="template_id"),
            "email_template_editor_api_url": reverse(
                "api-email-template-editor-new" if is_create else "api-email-template-editor", kwargs=template_kwargs
            ),
            "email_template_submit_url": reverse(
                "api-email-template-create" if is_create else "api-email-template-edit", kwargs=template_kwargs
            ),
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

    is_locked = template is not None and template.name in locked_email_template_names()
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
    requested_name = str(request.POST.get("name") or "").strip()
    if is_locked and requested_name and requested_name != template.name:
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
    template.name = name
    template.description = form.cleaned_data["description"]
    template.subject = form.cleaned_data["subject"]
    template.content = form.cleaned_data["text_content"]
    template.html_content = form.cleaned_data["html_content"]
    template.save()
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
        template.delete()
    except ProtectedError:
        return json_error("This template is in use and cannot be deleted.", status=400)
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


@json_get_only
@json_permission_required_any(_MANAGE_TEMPLATE_PERMISSIONS)
def email_template_content_api(request: HttpRequest, template_id: int) -> JsonResponse:
    """Content a compose card loads when the operator picks a template (templated_email.js)."""
    template = get_object_or_404(EmailTemplate, pk=template_id)
    return JsonResponse(
        {"subject": template.subject, "html_content": template.html_content, "text_content": template.content}
    )


@json_post_only
@json_permission_required(ASTRA_ADD_SEND_MAIL)
def email_template_render_preview(request: HttpRequest) -> JsonResponse:
    return render_templated_email_preview_response(request=request, context={})
