import datetime
import logging
from collections.abc import Callable
from typing import override

from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin import helpers
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from post_office.models import Email as PostOfficeEmail

from core.account_deletion import (
    ACCOUNT_DELETION_STATUS_EVENT_KEYS,
    execute_account_deletion_request,
    get_account_deletion_blockers,
    schedule_account_deletion_signal,
)
from core.email_context import user_email_context
from core.logging_extras import exception_log_fields
from core.templated_email import queue_templated_email
from core.views_utils import get_username

from ..models import AccountDeletionRequest

logger = logging.getLogger(__name__)


@admin.register(AccountDeletionRequest)
class AccountDeletionRequestAdmin(admin.ModelAdmin):
    APPROVE_SOURCE_STATUSES = (
        AccountDeletionRequest.Status.pending_review,
        AccountDeletionRequest.Status.pending_privilege_check,
        AccountDeletionRequest.Status.approved,
    )
    PENDING_PRIVILEGE_CHECK_SOURCE_STATUSES = (
        AccountDeletionRequest.Status.pending_review,
        AccountDeletionRequest.Status.approved,
    )
    CLOSE_SOURCE_STATUSES = AccountDeletionRequest.ACTIVE_STATUSES

    list_display = (
        "status",
        "username",
        "manual_review_flag",
        "blockers_summary",
        "created_at",
        "updated_at",
    )
    list_filter = ("status", "manual_review_required", "reason_category")
    search_fields = ("username", "admin_outcome_notes")
    ordering = ("-created_at", "-pk")
    actions = (
        "approve_requests",
        "mark_requests_pending_privilege_check",
        "reject_requests",
        "cancel_requests",
    )
    readonly_fields = (
        "username",
        "status",
        "reason_category",
        "reason_text",
        "manual_review_required",
        "blocker_codes",
        "fresh_auth_at",
        "reason_cleanup_due_at",
        "reason_text_cleared_at",
        "created_at",
        "updated_at",
    )
    fields = (
        "username",
        "status",
        "reason_category",
        "reason_text",
        "manual_review_required",
        "blocker_codes",
        "fresh_auth_at",
        "admin_outcome_notes",
        "reason_cleanup_due_at",
        "reason_text_cleared_at",
        "created_at",
        "updated_at",
    )
    approve_confirmation_template = "admin/core/accountdeletionrequest/approve_requests_confirmation.html"
    change_form_template = "admin/core/accountdeletionrequest/change_form.html"

    def menu_badge_count(self) -> int:
        return AccountDeletionRequest.objects.active().count()

    @admin.display(description="Manual review")
    def manual_review_flag(self, obj: AccountDeletionRequest) -> str:
        return "Yes" if obj.manual_review_required else "No"

    @admin.display(description="Blockers")
    def blockers_summary(self, obj: AccountDeletionRequest) -> str:
        return ", ".join(obj.blocker_codes) or "-"

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_delete_permission(self, request: HttpRequest, obj: object | None = None) -> bool:
        return False

    def _change_view_url(self, obj: AccountDeletionRequest) -> str:
        return reverse(
            f"admin:{self.model._meta.app_label}_{self.model._meta.model_name}_change",
            args=[obj.pk],
        )

    def _dispatch_single_request_action(
        self,
        request: HttpRequest,
        object_id: str,
        *,
        action_name: str,
        action: Callable[[HttpRequest, object], HttpResponse | None],
    ) -> HttpResponse:
        obj = self.get_object(request, object_id)
        if obj is None:
            raise Http404
        if not self.has_change_permission(request, obj=obj):
            raise PermissionDenied
        if request.method != "POST" or not request.POST.get("post"):
            return HttpResponseRedirect(self._change_view_url(obj))

        mutable_post = request.POST.copy()
        mutable_post["action"] = action_name
        mutable_post["post"] = "yes"
        mutable_post.setlist(helpers.ACTION_CHECKBOX_NAME, [str(obj.pk)])
        request.POST = mutable_post

        response = action(request, self.model.objects.filter(pk=obj.pk))
        return response or HttpResponseRedirect(self._change_view_url(obj))

    @override
    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, object] | None = None,
    ) -> HttpResponse:
        extra = extra_context or {}
        obj = self.get_object(request, object_id) if object_id is not None else None
        if obj is not None:
            extra["show_account_deletion_approve_button"] = obj.status in self.APPROVE_SOURCE_STATUSES
            extra["show_account_deletion_reject_button"] = obj.status in self.CLOSE_SOURCE_STATUSES
            extra["account_deletion_approve_url"] = reverse(
                f"admin:{self.model._meta.app_label}_{self.model._meta.model_name}_approve",
                args=[obj.pk],
            )
            extra["account_deletion_reject_url"] = reverse(
                f"admin:{self.model._meta.app_label}_{self.model._meta.model_name}_reject",
                args=[obj.pk],
            )
        return super().changeform_view(request, object_id=object_id, form_url=form_url, extra_context=extra)

    @override
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/approve/",
                self.admin_site.admin_view(self.approve_request_view),
                name="core_accountdeletionrequest_approve",
            ),
            path(
                "<path:object_id>/reject/",
                self.admin_site.admin_view(self.reject_request_view),
                name="core_accountdeletionrequest_reject",
            ),
        ]
        return custom + urls

    def _transition_requests(
        self,
        request: HttpRequest,
        queryset,
        *,
        new_status: str,
        allowed_source_statuses: tuple[str, ...],
        success_label: str,
        signal_event_key: str,
    ) -> None:
        updated = 0
        skipped = 0
        actor = get_username(request)

        for deletion_request in queryset:
            if deletion_request.status not in allowed_source_statuses:
                skipped += 1
                continue

            previous_label = deletion_request.get_status_display()
            deletion_request.status = new_status
            try:
                deletion_request.save()
            except Exception as exc:  # noqa: BLE001  reported to the admin as a message
                self.message_user(request, f"{deletion_request}: {exc}", level=messages.ERROR)
                continue

            self.log_change(
                request,
                deletion_request,
                [{"changed": {"fields": ["status"], "name": f"{previous_label} -> {success_label}"}}],
            )
            schedule_account_deletion_signal(
                event_key=signal_event_key,
                account_deletion_request_id=deletion_request.pk,
                actor=actor,
            )
            updated += 1

        if updated:
            self.message_user(request, f"Updated {updated} request(s) to {success_label}.", level=messages.SUCCESS)
        if skipped:
            self.message_user(
                request,
                f"Skipped {skipped} request(s) that cannot transition to {success_label}.",
                level=messages.WARNING,
            )

    @admin.action(description="Approve request(s)")
    def approve_requests(self, request: HttpRequest, queryset) -> HttpResponse | None:
        actor = get_username(request)
        selected_request_ids = list(
            dict.fromkeys(
                request_id
                for request_id in request.POST.getlist(helpers.ACTION_CHECKBOX_NAME)
                if str(request_id).strip()
            )
        )
        selected_requests = list(queryset)
        eligible_requests = [
            deletion_request
            for deletion_request in selected_requests
            if deletion_request.status in self.APPROVE_SOURCE_STATUSES
        ]

        if request.method != "POST" or not request.POST.get("post"):
            if not eligible_requests:
                self.message_user(
                    request,
                    (
                        f"Skipped {len(selected_requests)} request(s) that cannot execute deletion; "
                        "all selected rows are already closed."
                    ),
                    level=messages.WARNING,
                )
                return None

            opts = self.model._meta
            request.current_app = self.admin_site.name
            return TemplateResponse(
                request,
                self.approve_confirmation_template,
                {
                    **self.admin_site.each_context(request),
                    "title": "Approve and Execute Account Deletion Requests",
                    "opts": opts,
                    "queryset": selected_requests,
                    "eligible_requests": eligible_requests,
                    "ineligible_requests": [
                        deletion_request
                        for deletion_request in selected_requests
                        if deletion_request.status not in self.APPROVE_SOURCE_STATUSES
                    ],
                    "action_checkbox_name": helpers.ACTION_CHECKBOX_NAME,
                    "selected_request_ids": [str(deletion_request.pk) for deletion_request in selected_requests],
                    "media": self.media,
                    "changelist_url": reverse(
                        f"admin:{opts.app_label}_{opts.model_name}_changelist",
                    ),
                    # Confirm against explicit IDs only so Django admin cannot widen the
                    # destructive execution scope on repost when select_across was used.
                    "select_across": "0",
                },
            )

        if not selected_request_ids:
            self.message_user(
                request,
                "No explicit account deletion request IDs were supplied for confirmed execution.",
                level=messages.WARNING,
            )
            return None

        executed = 0
        skipped = 0

        for request_id in selected_request_ids:
            with transaction.atomic():
                try:
                    deletion_request = AccountDeletionRequest.objects.select_for_update().get(pk=request_id)
                except AccountDeletionRequest.DoesNotExist:
                    skipped += 1
                    continue

                if deletion_request.status not in self.APPROVE_SOURCE_STATUSES:
                    skipped += 1
                    continue

                already_approved = deletion_request.status == AccountDeletionRequest.Status.approved
                if not already_approved:
                    previous_label = deletion_request.get_status_display()
                    deletion_request.status = AccountDeletionRequest.Status.approved
                    try:
                        deletion_request.save()
                    except Exception as exc:  # noqa: BLE001  reported to the admin as a message
                        self.message_user(request, f"{deletion_request}: {exc}", level=messages.ERROR)
                        continue

                    self.log_change(
                        request,
                        deletion_request,
                        [{"changed": {"fields": ["status"], "name": f"{previous_label} -> Approved"}}],
                    )
                    schedule_account_deletion_signal(
                        event_key=ACCOUNT_DELETION_STATUS_EVENT_KEYS[AccountDeletionRequest.Status.approved],
                        account_deletion_request_id=deletion_request.pk,
                        actor=actor,
                    )

                approval_notification_already_queued = PostOfficeEmail.objects.filter(
                    context__template_name=settings.ACCOUNT_DELETION_APPROVED_EMAIL_TEMPLATE_NAME,
                    context__account_deletion_request_id=deletion_request.pk,
                ).exists()
                if not approval_notification_already_queued:
                    try:
                        recipient_context = user_email_context(username=deletion_request.username, respect_privacy=False)
                        recipient_email = recipient_context["email"]
                        if not recipient_email:
                            raise ValueError("The account has no email address.")

                        requested_at_utc = deletion_request.created_at.astimezone(datetime.UTC).strftime(
                            "%Y-%m-%d %H:%M UTC"
                        )
                        queue_templated_email(
                            recipients=[recipient_email],
                            sender=settings.DEFAULT_FROM_EMAIL,
                            template_name=settings.ACCOUNT_DELETION_APPROVED_EMAIL_TEMPLATE_NAME,
                            context={
                                **recipient_context,
                                "account_deletion_request_id": deletion_request.pk,
                                "requested_at_utc": requested_at_utc,
                            },
                        )
                    except Exception as exc:
                        # Nobody's account goes without telling them, so the approval is undone as well.
                        transaction.set_rollback(True)
                        logger.exception(
                            "Account deletion approval email failed request_id=%s",
                            deletion_request.pk,
                            extra=exception_log_fields(exc),
                        )
                        self.message_user(
                            request,
                            f"Nothing was deleted: the approval email to {deletion_request.username} "
                            f"could not be queued. {exc}",
                            level=messages.ERROR,
                        )
                        continue

                # Keep the row locked across execution so concurrent confirm posts cannot
                # run the same destructive request twice before the final status lands.
                try:
                    invalidated_sessions = execute_account_deletion_request(
                        deletion_request,
                        actor_username=actor,
                    )
                except Exception as exc:  # noqa: BLE001  recorded on the request, logged and shown to the admin below
                    logger.exception(
                        "Account deletion execution failed request_id=%s",
                        deletion_request.pk,
                        extra=exception_log_fields(exc),
                    )
                    blocker_codes, _warnings = get_account_deletion_blockers(deletion_request.username)
                    failure_message = str(exc)
                    if blocker_codes:
                        deletion_request.manual_review_required = True
                        deletion_request.blocker_codes = blocker_codes
                        try:
                            deletion_request.save(update_fields=["manual_review_required", "blocker_codes", "updated_at"])
                        except Exception as metadata_exc:  # noqa: BLE001  appended to the failure message shown below
                            failure_message = f"{failure_message} Blocker metadata update failed: {metadata_exc}"

                    self.log_change(request, deletion_request, f"Deletion execution failed: {failure_message}")
                    self.message_user(request, f"{deletion_request}: {failure_message}", level=messages.ERROR)
                    continue

                deletion_request.status = AccountDeletionRequest.Status.completed
                try:
                    deletion_request.save()
                except Exception as exc:  # noqa: BLE001  recorded on the request and shown to the admin below
                    deletion_request.status = AccountDeletionRequest.Status.approved
                    self.log_change(
                        request,
                        deletion_request,
                        f"Deletion execution failed after FreeIPA delete: {exc}",
                    )
                    self.message_user(request, f"{deletion_request}: {exc}", level=messages.ERROR)
                    continue

                self.log_change(
                    request,
                    deletion_request,
                    (
                        f"Approved -> Completed; executed account deletion for {deletion_request.username}; "
                        f"invalidated {invalidated_sessions} session(s)."
                    ),
                )
                schedule_account_deletion_signal(
                    event_key=ACCOUNT_DELETION_STATUS_EVENT_KEYS[AccountDeletionRequest.Status.completed],
                    account_deletion_request_id=deletion_request.pk,
                    actor=actor,
                )
                executed += 1

        if executed:
            self.message_user(request, f"Approved and executed {executed} request(s).", level=messages.SUCCESS)
        if skipped:
            self.message_user(
                request,
                "Skipped "
                f"{skipped} request(s) that cannot transition to {AccountDeletionRequest.Status.approved.label}.",
                level=messages.WARNING,
            )

    def approve_request_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        return self._dispatch_single_request_action(
            request,
            object_id,
            action_name="approve_requests",
            action=self.approve_requests,
        )

    @admin.action(description="Mark as pending privilege check")
    def mark_requests_pending_privilege_check(self, request: HttpRequest, queryset) -> None:
        self._transition_requests(
            request,
            queryset,
            new_status=AccountDeletionRequest.Status.pending_privilege_check,
            allowed_source_statuses=self.PENDING_PRIVILEGE_CHECK_SOURCE_STATUSES,
            success_label=AccountDeletionRequest.Status.pending_privilege_check.label,
            signal_event_key=ACCOUNT_DELETION_STATUS_EVENT_KEYS[AccountDeletionRequest.Status.pending_privilege_check],
        )

    @admin.action(description="Reject request(s)")
    def reject_requests(self, request: HttpRequest, queryset) -> None:
        self._transition_requests(
            request,
            queryset,
            new_status=AccountDeletionRequest.Status.rejected,
            allowed_source_statuses=self.CLOSE_SOURCE_STATUSES,
            success_label=AccountDeletionRequest.Status.rejected.label,
            signal_event_key=ACCOUNT_DELETION_STATUS_EVENT_KEYS[AccountDeletionRequest.Status.rejected],
        )

    def reject_request_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        return self._dispatch_single_request_action(
            request,
            object_id,
            action_name="reject_requests",
            action=self.reject_requests,
        )

    @admin.action(description="Cancel request(s)")
    def cancel_requests(self, request: HttpRequest, queryset) -> None:
        self._transition_requests(
            request,
            queryset,
            new_status=AccountDeletionRequest.Status.cancelled,
            allowed_source_statuses=self.CLOSE_SOURCE_STATUSES,
            success_label=AccountDeletionRequest.Status.cancelled.label,
            signal_event_key=ACCOUNT_DELETION_STATUS_EVENT_KEYS[AccountDeletionRequest.Status.cancelled],
        )
