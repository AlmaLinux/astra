import datetime
import json
import secrets
import time
from typing import Any, override

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import path, reverse
from django.utils.html import format_html

from core.signals import CANONICAL_SIGNALS

from ..models import MattermostWebhookEndpoint

EVENT_KEY_CHOICES = [(key, key) for key in sorted(CANONICAL_SIGNALS.keys())]
PRIORITY_LEVEL_CHOICES = [
    ("", "No priority"),
    ("standard", "Standard"),
    ("important", "Important"),
    ("urgent", "Urgent"),
]


class MattermostWebhookEndpointAdminForm(forms.ModelForm):
    events = forms.MultipleChoiceField(
        choices=EVENT_KEY_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Select the event keys this endpoint should receive.",
    )
    priority_level = forms.ChoiceField(
        choices=PRIORITY_LEVEL_CHOICES,
        required=False,
        label="Priority",
        help_text="Set message priority. Use Important or Urgent to enable acknowledgement options.",
    )
    priority_requested_ack = forms.BooleanField(
        required=False,
        label="Requested acknowledgement",
        help_text="Requires Important or Urgent priority.",
    )
    priority_persistent_notifications = forms.BooleanField(
        required=False,
        label="Persistent notifications",
        help_text="Only for Urgent priority. Sends repeated notifications until acknowledged.",
    )

    class Meta:
        model = MattermostWebhookEndpoint
        fields = "__all__"

    @override
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "priority" in self.fields:
            # Replace raw JSON editing with structured controls below.
            self.fields.pop("priority")

        self.fields["condition"].help_text = (
            "Only send when this if expression is true, using the template variables below "
            '(for example: membership_type_category == "sponsorship" and days <= 7). '
            "Every variable must exist for every selected event; split events into separate webhooks if needed. "
            "Leave blank to send every selected event."
        )
        self.fields["text"].help_text = (
            "Django template syntax is supported using the template variables below "
            "(for example: {{ actor }}, {{ election.name }}). Tags like load, include and debug are not available. "
            "Leave blank to use default event text."
        )
        self.fields["attachments"].help_text = (
            "JSON list of Mattermost attachments. String values may include "
            "Django template syntax. Leave blank to use default attachments."
            "See https://developers.mattermost.com/integrate/reference/message-attachments/ for details."
        )
        self.fields["props"].help_text = (
            "JSON object merged into Mattermost props. Useful for metadata "
            "like card content shown in the right-hand panel."
            "See https://developers.mattermost.com/integrate/webhooks/incoming/ for details."
        )

        configured_events: list[str] = []
        if isinstance(self.instance.events, list):
            configured_events.extend([item for item in self.instance.events if isinstance(item, str)])

        unknown_events = [
            key
            for key in configured_events
            if key not in CANONICAL_SIGNALS
        ]
        if unknown_events:
            current_choices = list(self.fields["events"].choices)
            current_choices.extend([(key, f"{key} (unknown)") for key in sorted(set(unknown_events))])
            self.fields["events"].choices = current_choices

        if configured_events:
            self.initial["events"] = configured_events

        priority_payload = self.instance.priority if isinstance(self.instance.priority, dict) else None
        if priority_payload:
            configured_priority = priority_payload.get("priority")
            if isinstance(configured_priority, str) and configured_priority:
                allowed_values = {choice[0] for choice in PRIORITY_LEVEL_CHOICES if choice[0]}
                if configured_priority not in allowed_values:
                    self.fields["priority_level"].choices = [
                        *self.fields["priority_level"].choices,
                        (configured_priority, f"{configured_priority} (custom)"),
                    ]
                self.initial["priority_level"] = configured_priority
            self.initial["priority_requested_ack"] = bool(priority_payload.get("requested_ack"))
            self.initial["priority_persistent_notifications"] = bool(
                priority_payload.get("persistent_notifications")
            )

    def clean_events(self) -> list[str]:
        return list(dict.fromkeys(self.cleaned_data["events"]))

    @override
    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()

        if "events" in cleaned:
            from core import mattermost_webhooks

            if cleaned.get("condition"):
                for error in mattermost_webhooks.condition_errors(cleaned["condition"], cleaned["events"]):
                    self.add_error("condition", error)
            for field in ("text", "attachments"):
                for error in mattermost_webhooks.template_errors(cleaned.get(field), cleaned["events"]):
                    self.add_error(field, error)

        priority_level = cleaned.get("priority_level", "")
        requested_ack = bool(cleaned.get("priority_requested_ack"))
        persistent_notifications = bool(cleaned.get("priority_persistent_notifications"))

        if not priority_level:
            if requested_ack:
                self.add_error("priority_requested_ack", "Set priority to Important or Urgent to request acknowledgement.")
            if persistent_notifications:
                self.add_error(
                    "priority_persistent_notifications",
                    "Set priority to Urgent to enable persistent notifications.",
                )
            cleaned["priority"] = None
            return cleaned

        if requested_ack and priority_level not in {"important", "urgent"}:
            self.add_error("priority_requested_ack", "Requested acknowledgement is only available for Important or Urgent.")

        if persistent_notifications and priority_level != "urgent":
            self.add_error("priority_persistent_notifications", "Persistent notifications are only available for Urgent.")

        priority_payload: dict[str, object] = {"priority": priority_level}
        if requested_ack:
            priority_payload["requested_ack"] = True
        if persistent_notifications:
            priority_payload["persistent_notifications"] = True

        cleaned["priority"] = priority_payload
        return cleaned

    @override
    def save(self, commit: bool = True) -> MattermostWebhookEndpoint:
        instance = super().save(commit=False)
        instance.priority = self.cleaned_data.get("priority")

        if commit:
            instance.save()
            self.save_m2m()

        return instance


@admin.register(MattermostWebhookEndpoint)
class MattermostWebhookEndpointAdmin(admin.ModelAdmin):
    form = MattermostWebhookEndpointAdminForm
    change_form_template = "admin/core/mattermostwebhookendpoint/change_form.html"

    list_display = ["label", "url_masked", "enabled", "events_summary", "condition_status"]
    list_filter = ["enabled"]
    # Not the URL: a search would let an admin probe its token.
    search_fields = ["label"]
    save_on_top = True

    fieldsets = [
        ("Endpoint", {"fields": ["label", "url", "enabled"]}),
        ("Routing", {"fields": ["events"]}),
        ("Condition", {"fields": ["condition"]}),
        ("Mattermost overrides", {"fields": ["channel", "username", "icon_url"]}),
        ("Message content (optional)", {"fields": ["text", "attachments", "props"]}),
        (
            "Priority (optional)",
            {
                "fields": [
                    "priority_level",
                    "priority_requested_ack",
                    "priority_persistent_notifications",
                ]
            },
        ),
    ]

    class Media:
        js = ("core/js/mattermost_webhook_template_variables.js", "core/js/mattermost_webhook_test_button.js")

    @override
    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: MattermostWebhookEndpoint | None = None,
    ) -> HttpResponse:
        from core import mattermost_webhooks

        # Every event is rendered; the page script reveals the ticked ones without a save.
        # Variables are listed alphabetically, so a name is easy to find in a long list.
        context["template_variables_common"] = dict(sorted(mattermost_webhooks._COMMON_TEMPLATE_VARIABLES.items()))
        context["template_variables_by_event"] = [
            (
                event_key,
                mattermost_webhooks._event_title(event_key),
                dict(sorted(mattermost_webhooks._EVENT_TEMPLATE_VARIABLES[event_key].items())),
            )
            for event_key in sorted(CANONICAL_SIGNALS)
        ]
        # The bound value, so a re-rendered invalid POST keeps the events just ticked.
        context["selected_event_keys"] = context["adminform"].form["events"].value() or []
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)

    @admin.display(description="URL")
    def url_masked(self, obj: MattermostWebhookEndpoint) -> str:
        return obj.masked_url

    def events_summary(self, obj: MattermostWebhookEndpoint) -> str:
        events = obj.events if isinstance(obj.events, list) else []
        normalized = [item for item in events if isinstance(item, str)]
        if len(normalized) <= 3:
            return ", ".join(normalized) or "(none)"
        return f"{', '.join(normalized[:3])} +{len(normalized) - 3} more"

    events_summary.short_description = "Events"  # type: ignore[attr-defined]

    @admin.display(description="Condition")
    def condition_status(self, obj: MattermostWebhookEndpoint) -> str:
        if not obj.condition:
            return ""

        from core import mattermost_webhooks

        # Re-validated on display: a deleted membership type can invalidate a condition after it was saved.
        events = [item for item in obj.events if isinstance(item, str)] if isinstance(obj.events, list) else []
        errors = mattermost_webhooks.condition_errors(obj.condition, events)
        if errors:
            return format_html("<span style='color: #c00;'>&#9888; {}</span>", " ".join(errors))
        return obj.condition

    @override
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<int:pk>/test/",
                self.admin_site.admin_view(self.test_notification_view),
                name="core_mattermostwebhookendpoint_test",
            ),
        ]
        return custom + urls

    def test_notification_view(self, request: HttpRequest, pk: int) -> HttpResponseRedirect:
        obj = self.get_object(request, str(pk))
        if obj is None:
            raise Http404("Mattermost webhook endpoint not found.")

        if not self.has_change_permission(request, obj=obj):
            raise PermissionDenied

        change_url = reverse("admin:core_mattermostwebhookendpoint_change", args=[obj.pk])
        if request.method != "POST":
            self.message_user(request, "Test notifications must be sent with POST.", level=messages.WARNING)
            return redirect(change_url)

        now_iso = datetime.datetime.now(datetime.UTC).isoformat()
        endpoint_label = str(obj.label or obj.pk)
        test_ref = secrets.token_hex(4)
        started_at = time.monotonic()

        from core import mattermost_webhooks

        actor = str(request.user)
        payload = mattermost_webhooks.build_admin_test_payload(
            obj,
            endpoint_label=endpoint_label,
            timestamp_iso=now_iso,
            actor=actor,
            test_ref=test_ref,
        )
        outbound_payload = mattermost_webhooks._apply_default_identity(payload)
        payload_json = json.dumps(outbound_payload, sort_keys=True, default=str)
        url_hash = mattermost_webhooks._url_hash(obj.url)
        mattermost_webhooks.logger.info(
            "mattermost.admin_test_start ref=%s endpoint_id=%s url_hash=%s actor=%s",
            test_ref,
            obj.pk,
            url_hash,
            actor,
            extra={
                "endpoint_id": obj.pk,
                "url_hash": url_hash,
                "test_ref": test_ref,
                "actor": actor,
            },
        )

        unexpected: Exception | None = None
        try:
            success, status_code, error, exc_type, response_excerpt = mattermost_webhooks.post_mattermost_payload(
                obj,
                outbound_payload,
            )
        except Exception as exc:  # noqa: BLE001  logged below with a sanitized error and shown to the admin
            unexpected = exc
            success, status_code, error, exc_type, response_excerpt = (
                False,
                None,
                mattermost_webhooks._sanitize_error(exc),
                type(exc).__name__,
                None,
            )
        duration_ms = round((time.monotonic() - started_at) * 1000, 1)

        if success:
            mattermost_webhooks.logger.info(
                "mattermost.admin_test_success ref=%s endpoint_id=%s url_hash=%s status_code=%s duration_ms=%s",
                test_ref,
                obj.pk,
                url_hash,
                status_code,
                duration_ms,
                extra={
                    "endpoint_id": obj.pk,
                    "url_hash": url_hash,
                    "status_code": status_code,
                    "test_ref": test_ref,
                    "duration_ms": duration_ms,
                },
            )
            self.message_user(
                request,
                f"Test notification sent successfully (Mattermost responded {status_code}). Ref: {test_ref}.",
                level=messages.SUCCESS,
            )
            return redirect(change_url)

        mattermost_webhooks.logger.error(
            "mattermost.admin_test_failed ref=%s endpoint_id=%s url_hash=%s status_code=%s error=%s exc_type=%s response_excerpt=%s payload_json=%s duration_ms=%s",
            test_ref,
            obj.pk,
            url_hash,
            status_code,
            error,
            exc_type,
            response_excerpt or "-",
            payload_json,
            duration_ms,
            extra={
                "endpoint_id": obj.pk,
                "url_hash": url_hash,
                "status_code": status_code,
                "error": error,
                "exc_type": exc_type,
                "response_excerpt": response_excerpt,
                "payload_json": payload_json,
                "test_ref": test_ref,
                "duration_ms": duration_ms,
            },
            exc_info=unexpected,
        )
        if status_code is None:
            failure = f"Test failed: {error}. Ref: {test_ref}."
        else:
            response_details = f" Response: {response_excerpt}." if response_excerpt else ""
            failure = f"Test failed: HTTP {status_code} from Mattermost.{response_details} Ref: {test_ref}."
        self.message_user(request, failure, level=messages.ERROR)
        return redirect(change_url)
