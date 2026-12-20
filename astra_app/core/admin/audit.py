from typing import override

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from core.admin._base import ReadOnlyModelAdmin

from ..models import AuditLogEntry, MembershipTerminationFeedback


@admin.register(AuditLogEntry)
class AuditLogEntryAdmin(ReadOnlyModelAdmin):
    list_display = ("election", "timestamp", "event_type", "is_public")
    list_filter = ("election", "is_public", "event_type")
    search_fields = ("event_type",)
    ordering = ("-timestamp", "id")
    readonly_fields = (
        "election",
        "timestamp",
        "event_type",
        "payload",
        "is_public",
    )

    @override
    def get_queryset(self, request: HttpRequest) -> QuerySet[AuditLogEntry]:
        # Each row pairs a ballot hash (also on the voter's receipt) with a submit time, so
        # staff could tie a voter to a ballot. Managers get per-day counts on the audit page.
        return super().get_queryset(request).exclude(event_type="ballot_submitted")


@admin.register(MembershipTerminationFeedback)
class MembershipTerminationFeedbackAdmin(ReadOnlyModelAdmin):
    """Why members left; the free text is cleared by selfservice_lifecycle_cleanup after 30 days."""

    list_display = (
        "membership_log__target_username",
        "membership_log__membership_type",
        "reason_category",
        "created_at",
    )
    list_filter = ("reason_category", "membership_log__membership_type")
    list_select_related = ("membership_log",)
    search_fields = ("membership_log__target_username",)
    ordering = ("-created_at", "-pk")
    fields = (
        "membership_log",
        "reason_category",
        "reason_text",
        "reason_cleanup_due_at",
        "reason_text_cleared_at",
        "created_at",
    )

    def menu_badge_count(self) -> int:
        """Feedback whose free text hasn't been purged yet (feedback without text has nothing to purge)."""
        return MembershipTerminationFeedback.objects.exclude(reason_text="").count()
