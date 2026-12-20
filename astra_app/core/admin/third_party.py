from typing import override

from django.contrib import admin, messages
from django.http import Http404
from django.utils.html import format_html
from django.utils.text import Truncator

from core.admin._base import ReadOnlyModelAdmin, _safe_reregister


def _override_post_office_log_admin():
    """Disable manual creation of django-post-office Log rows in admin.

    This is a temporary local workaround until https://github.com/ui/django-post_office/pull/503 is merged and released.
    """

    try:
        from post_office.admin import LogAdmin as PostOfficeLogAdmin
        from post_office.models import Log
    except ImportError:
        return

    class ReadOnlyAddLogAdmin(ReadOnlyModelAdmin, PostOfficeLogAdmin):
        pass

    _safe_reregister(Log, ReadOnlyAddLogAdmin)


_override_post_office_log_admin()


def _override_post_office_template_admin() -> None:
    """Make django-post-office's EmailTemplate admin view-only.

    Templates are saved through the editor API, which enforces the system-template permission and
    the election email checks; the stock admin would skip all of them.
    """

    try:
        from post_office.admin import EmailTemplateAdmin as PostOfficeEmailTemplateAdmin
        from post_office.models import EmailTemplate
    except ImportError:
        return

    class ReadOnlyEmailTemplateAdmin(ReadOnlyModelAdmin, PostOfficeEmailTemplateAdmin):
        pass

    _safe_reregister(EmailTemplate, ReadOnlyEmailTemplateAdmin)


_override_post_office_template_admin()


def _override_post_office_email_admin() -> None:
    """Make django-post-office Email change view resilient to SMTP issues.

    django-post-office's EmailAdmin.get_fieldsets() eagerly renders the email
    preview by calling obj.email_message(), which opens an SMTP connection.
    In dev we intentionally allow flaky SMTP (Mailpit chaos triggers), so the
    admin page should not 500 if SMTP disconnects.
    """

    try:
        from post_office.admin import AttachmentInline
        from post_office.admin import EmailAdmin as PostOfficeEmailAdmin
        from post_office.models import STATUS, Email
    except ImportError:
        return

    _ELECTION_EMAIL_REDACTED = "Hidden: election emails carry voting credentials and ballot receipts."

    @admin.action(description="Requeue selected emails")
    def requeue(modeladmin, request, queryset):
        # post_office's action, minus election emails: a stored receipt or credential must not be sent again.
        queryset.exclude(context__has_key="election_id").update(status=STATUS.queued)

    class SafeEmailAdmin(PostOfficeEmailAdmin):
        readonly_fields = [*PostOfficeEmailAdmin.readonly_fields, "recipient_delivery_summary"]
        actions = [requeue]

        @admin.display(description="Subject", ordering="subject")
        def shortened_subject(self, instance):
            if instance.context and instance.template_id is None:
                return Truncator(instance.subject).chars(100)
            return super().shortened_subject(instance)

        @admin.display(description="Recipient delivery summary")
        def recipient_delivery_summary(self, obj):
            summary = "No aggregate recipient status recorded."
            if obj.recipient_delivery_status is not None:
                summary = obj.get_recipient_delivery_status_display()

            recipient_count = 0
            for value in (obj.to, obj.cc, obj.bcc):
                if isinstance(value, str):
                    recipient_count += len([item for item in value.split(",") if item.strip()])
                elif value:
                    recipient_count += len(value)

            if recipient_count > 1:
                return format_html(
                    "{}<div class='help text-muted small'>{}</div>",
                    summary,
                    "Single rolled-up status across all recipients. Individual recipient outcomes may differ.",
                )
            return summary

        # Credential and receipt emails (receipts carry the ballot hash) would let an admin tie a
        # voter to their ballot; recipients, dates and status stay visible.
        @staticmethod
        def _is_election_email(email: Email) -> bool:
            return bool(email.context) and "election_id" in email.context

        @override
        def has_change_permission(self, request, obj=None):
            # The stored body is sent as stored, so a changed `bcc` plus Resend would mail a voter's
            # receipt or credential. post_office's resend view needs this permission, too.
            if obj is not None and self._is_election_email(obj):
                return False
            return super().has_change_permission(request, obj)

        @admin.display(description="Mail Body")
        @override
        def render_plaintext_body(self, instance):
            if self._is_election_email(instance):
                return _ELECTION_EMAIL_REDACTED
            return super().render_plaintext_body(instance)

        @admin.display(description="HTML Body")
        @override
        def render_html_body(self, instance):
            if self._is_election_email(instance):
                return _ELECTION_EMAIL_REDACTED
            return super().render_html_body(instance)

        @override
        def _get_html_payload(self, instance):
            # Feeds the sandboxed preview page too.
            if self._is_election_email(instance):
                return None
            return super()._get_html_payload(instance)

        @override
        def fetch_email_image(self, request, pk, content_id):
            if self._is_election_email(self._get_object_or_deny(request, pk, "view")):
                raise Http404
            return super().fetch_email_image(request, pk, content_id)

        @override
        def get_inline_instances(self, request, obj=None):
            inlines = super().get_inline_instances(request, obj)
            if obj is not None and self._is_election_email(obj):
                return [inline for inline in inlines if not isinstance(inline, AttachmentInline)]
            return inlines

        @override
        def get_fieldsets(self, request, obj=None):
            try:
                fieldsets = super().get_fieldsets(request, obj=obj)
            except Exception as e:  # noqa: BLE001  the preview needs SMTP; the failure is shown to the admin as a warning
                messages.warning(request, f"Unable to render email preview: {e}")

                fields: list[object] = [
                    "from_email",
                    "to",
                    "cc",
                    "bcc",
                    "recipient_delivery_summary",
                    "priority",
                    ("status", "scheduled_time"),
                ]
                if obj is not None and obj.message_id:
                    fields.insert(0, "message_id")
                return [(None, {"fields": fields})]

            general_name, general_options = fieldsets[0]
            general_fields = list(general_options.get("fields", ()))
            if "recipient_delivery_summary" not in general_fields:
                insert_at = 5 if "message_id" in general_fields else 4
                insert_at = min(insert_at, len(general_fields))
                general_fields.insert(insert_at, "recipient_delivery_summary")

            updated_fieldsets = [(general_name, {**general_options, "fields": general_fields})]
            updated_fieldsets.extend(fieldsets[1:])
            return updated_fieldsets

    _safe_reregister(Email, SafeEmailAdmin)


_override_post_office_email_admin()


def _override_django_ses_admin():
    """Register django-ses models with sensible admin defaults.

    Note: Django admin LogEntry writes require a DB-backed user row.
    This project authenticates via FreeIPA, but the middleware
    `core.middleware_admin_log.AdminShadowUserLogEntryMiddleware` provides a
    minimal DB "shadow user" in /admin/ so auditing works normally.
    """

    try:
        from django_ses.models import BlacklistedEmail, SESStat
    except ImportError:
        return

    class SESStatAdmin(ReadOnlyModelAdmin):
        list_display = ("date", "delivery_attempts", "bounces", "complaints", "rejects")
        ordering = ("-date",)

    class BlacklistedEmailAdmin(admin.ModelAdmin):
        list_display = ("email",)
        search_fields = ("email",)
        ordering = ("email",)

    _safe_reregister(SESStat, SESStatAdmin)
    _safe_reregister(BlacklistedEmail, BlacklistedEmailAdmin)


_override_django_ses_admin()
