from django.urls import path

from core import views_membership
from core.views_auth import (
    browser_approval_confirm_api,
    browser_approval_request_api,
    otp_sync_api,
    password_expired_api,
    password_reset_confirm_api,
    password_reset_request_api,
)
from core.views_elections.audit import election_audit_log_api, election_audit_summary_api
from core.views_elections.ballot_verify import ballot_verify_api
from core.views_elections.detail import (
    election_detail_candidates_api,
    election_detail_eligible_voters_api,
    election_detail_ineligible_voters_api,
    election_detail_page_api,
    elections_api,
)
from core.views_elections.edit import election_delete_draft_api, election_edit_api, election_save_draft_api
from core.views_elections.lifecycle import (
    election_auto_end_api,
    election_auto_start_api,
    election_conclude_api,
    election_credential_email_template_api,
    election_extend_end_api,
    election_mail_progress_api,
    election_send_mail_credentials_api,
    election_start_api,
    election_start_preview_api,
    election_tally_api,
)
from core.views_elections.reporting import elections_turnout_report_detail_api
from core.views_elections.search import (
    election_eligible_groups_search_api,
    election_eligible_users_search_api,
    election_email_render_preview_api,
    election_nomination_users_search_api,
)
from core.views_elections.vote import election_vote_api, election_vote_submit
from core.views_groups import (
    group_action_api,
    group_detail_info_api,
    group_detail_leaders_api,
    group_detail_members_api,
    group_edit_api,
    group_member_groups_search_api,
    group_member_users_search_api,
    groups_api,
)
from core.views_invitations_api import (
    account_invitations_accepted_detail_api,
    account_invitations_bulk_api,
    account_invitations_dismiss_api,
    account_invitations_pending_detail_api,
    account_invitations_refresh_api,
    account_invitations_resend_api,
    account_invitations_send_api,
    account_invitations_upload_api,
)
from core.views_mail_images import email_images_delete_api, email_images_detail_api, email_images_upload_api
from core.views_mail_progress import mail_progress_ack_api, mail_progress_api
from core.views_membership.audit_log import membership_audit_log_detail_api
from core.views_membership.minutes import membership_minutes_api
from core.views_membership.statistics import (
    stats_membership_accounts_api,
    stats_membership_period_api,
    stats_membership_renewals_api,
    stats_membership_today_api,
)
from core.views_membership.stats import (
    stats_membership_active_memberships_chart_detail_api,
    stats_membership_composition_charts_detail_api,
    stats_membership_retention_chart_detail_api,
    stats_membership_summary_api,
    stats_membership_trends_charts_detail_api,
)
from core.views_organizations import (
    organization_claim_api,
    organization_create_api,
    organization_delete_api,
    organization_detail_page_api,
    organization_edit_api,
    organization_form_detail_api,
    organization_representatives_search_api,
    organization_sponsorship_invoice_regenerate_api,
    organizations_api,
)
from core.views_registration import activate_api, address_api, confirm_api, register_api
from core.views_search import global_search_api
from core.views_send_mail import (
    send_mail_attachments_upload,
    send_mail_detail_api,
    send_mail_recipients_api,
    send_mail_render_preview,
    send_mail_send_api,
)
from core.views_settings.account_deletion import (
    settings_account_deletion_cancel_api,
    settings_account_deletion_request_api,
    settings_membership_terminate_api,
)
from core.views_settings.agreements import settings_agreement_sign_api
from core.views_settings.avatar import settings_avatar_delete_api, settings_avatar_upload_api
from core.views_settings.email_validation import (
    settings_email_validate_api,
    settings_email_validate_detail_api,
)
from core.views_settings.otp import (
    settings_otp_add_api,
    settings_otp_confirm_api,
    settings_otp_delete_api,
    settings_otp_disable_api,
    settings_otp_enable_api,
    settings_otp_rename_api,
)
from core.views_settings.password import settings_password_api
from core.views_settings.profile import (
    settings_emails_api,
    settings_keys_api,
    settings_privacy_api,
    settings_profile_api,
    settings_socials_api,
)
from core.views_settings.shell import settings_detail_api
from core.views_templated_email import (
    email_template_content_api,
    email_template_delete_api,
    email_template_edit_api,
    email_template_editor_api,
    email_template_render_preview,
    email_templates_detail_api,
)
from core.views_users import user_profile_detail_api, users_api

urlpatterns = [
    # Anonymous flows (LoginRequiredMiddleware exempts the "auth/" prefix); they refuse signed-in users.
    path("auth/password-reset", password_reset_request_api, name="api-password-reset-request"),
    path("auth/password-reset/confirm", password_reset_confirm_api, name="api-password-reset-confirm"),
    path("auth/browser-approval", browser_approval_request_api, name="api-browser-approval-request"),
    path("auth/browser-approval/confirm", browser_approval_confirm_api, name="api-browser-approval-confirm"),
    path("auth/password-expired", password_expired_api, name="api-password-expired"),
    path("auth/otp-sync", otp_sync_api, name="api-otp-sync"),
    path("auth/register", register_api, name="api-register"),
    path("auth/register/confirm", confirm_api, name="api-register-confirm"),
    path("auth/register/address", address_api, name="api-register-address"),
    path("auth/register/activate", activate_api, name="api-register-activate"),
    path("search", global_search_api, name="api-search"),
    path(
        "users",
        users_api,
        name="api-users",
    ),
    path(
        "users/<str:username>/profile/detail",
        user_profile_detail_api,
        name="api-user-profile-detail",
    ),
    path(
        "organizations/<int:organization_id>/detail",
        organization_detail_page_api,
        name="api-organization-detail-page",
    ),
    path(
        "organizations",
        organizations_api,
        name="api-organizations",
    ),
    path(
        "organizations/representatives/search",
        organization_representatives_search_api,
        name="api-organization-representatives-search",
    ),
    path(
        "groups",
        groups_api,
        name="api-groups",
    ),
    path(
        "groups/member-groups/search",
        group_member_groups_search_api,
        name="api-group-member-groups-search",
    ),
    path(
        "groups/member-users/search",
        group_member_users_search_api,
        name="api-group-member-users-search",
    ),
    path(
        "groups/<str:name>/info",
        group_detail_info_api,
        name="api-group-detail-info",
    ),
    path(
        "groups/<str:name>/leaders",
        group_detail_leaders_api,
        name="api-group-detail-leaders",
    ),
    path(
        "groups/<str:name>/members",
        group_detail_members_api,
        name="api-group-detail-members",
    ),
    path(
        "groups/<str:name>/action",
        group_action_api,
        name="api-group-action",
    ),
    path(
        "groups/<str:name>/edit",
        group_edit_api,
        name="api-group-edit",
    ),
    path(
        "elections",
        elections_api,
        name="api-elections",
    ),
    path(
        "elections/<int:election_id>/detail",
        election_detail_page_api,
        name="api-election-detail-page",
    ),
    # The draft editor; election id 0 is a new, unsaved election.
    path("elections/<int:election_id>/edit", election_edit_api, name="api-election-edit"),
    path("elections/<int:election_id>/edit/save", election_save_draft_api, name="api-election-save-draft"),
    path("elections/<int:election_id>/delete", election_delete_draft_api, name="api-election-delete-draft"),
    path(
        "elections/<int:election_id>/eligible-users/search",
        election_eligible_users_search_api,
        name="api-election-eligible-users-search",
    ),
    path(
        "elections/<int:election_id>/nomination-users/search",
        election_nomination_users_search_api,
        name="api-election-nomination-users-search",
    ),
    path(
        "elections/eligible-groups/search",
        election_eligible_groups_search_api,
        name="api-election-eligible-groups-search",
    ),
    path(
        "elections/<int:election_id>/email/render-preview",
        election_email_render_preview_api,
        name="api-election-email-render-preview",
    ),
    path(
        "elections/<int:election_id>/candidates",
        election_detail_candidates_api,
        name="api-election-detail-candidates",
    ),
    path(
        "elections/<int:election_id>/eligible-voters",
        election_detail_eligible_voters_api,
        name="api-election-detail-eligible-voters",
    ),
    path(
        "elections/<int:election_id>/ineligible-voters",
        election_detail_ineligible_voters_api,
        name="api-election-detail-ineligible-voters",
    ),
    path(
        "elections/<int:election_id>/audit-log",
        election_audit_log_api,
        name="api-election-audit-log",
    ),
    path(
        "elections/<int:election_id>/audit-summary",
        election_audit_summary_api,
        name="api-election-audit-summary",
    ),
    path(
        "elections/<int:election_id>/extend-end",
        election_extend_end_api,
        name="api-election-extend-end",
    ),
    path(
        "elections/<int:election_id>/conclude",
        election_conclude_api,
        name="api-election-conclude",
    ),
    path("elections/<int:election_id>/auto-start", election_auto_start_api, name="api-election-auto-start"),
    path("elections/<int:election_id>/auto-end", election_auto_end_api, name="api-election-auto-end"),
    path("elections/<int:election_id>/start", election_start_api, name="api-election-start"),
    path(
        "elections/<int:election_id>/start-preview",
        election_start_preview_api,
        name="api-election-start-preview",
    ),
    path("mail-progress", mail_progress_api, name="api-mail-progress"),
    path("mail-progress/ack", mail_progress_ack_api, name="api-mail-progress-ack"),
    path(
        "elections/<int:election_id>/mail-progress",
        election_mail_progress_api,
        name="api-election-mail-progress",
    ),
    path(
        "elections/<int:election_id>/tally",
        election_tally_api,
        name="api-election-tally",
    ),
    path(
        "elections/<int:election_id>/send-mail-credentials",
        election_send_mail_credentials_api,
        name="api-election-send-mail-credentials",
    ),
    path(
        "elections/<int:election_id>/credential-email-template",
        election_credential_email_template_api,
        name="api-election-credential-email-template",
    ),
    path(
        "elections/reports/turnout/detail",
        elections_turnout_report_detail_api,
        name="api-elections-turnout-report-detail",
    ),
    path(
        "elections/<int:election_id>/vote",
        election_vote_api,
        name="api-election-vote",
    ),
    path(
        "elections/<int:election_id>/vote/submit",
        election_vote_submit,
        name="api-election-vote-submit",
    ),
    path(
        "elections/ballot/verify",
        ballot_verify_api,
        name="api-ballot-verify",
    ),
    path(
        "membership/request/detail",
        views_membership.membership_request_form_detail_api,
        name="api-membership-request-form-detail",
    ),
    path(
        "settings/detail",
        settings_detail_api,
        name="api-settings-detail",
    ),
    path(
        "settings/emails/validate/detail",
        settings_email_validate_detail_api,
        name="api-settings-email-validate-detail",
    ),
    path("settings/emails/validate", settings_email_validate_api, name="api-settings-email-validate"),
    path("settings/profile", settings_profile_api, name="api-settings-profile"),
    path("settings/emails", settings_emails_api, name="api-settings-emails"),
    path("settings/socials", settings_socials_api, name="api-settings-socials"),
    path("settings/keys", settings_keys_api, name="api-settings-keys"),
    path("settings/password", settings_password_api, name="api-settings-password"),
    path("settings/privacy", settings_privacy_api, name="api-settings-privacy"),
    path("settings/agreements/sign", settings_agreement_sign_api, name="api-settings-agreement-sign"),
    path("settings/otp/add", settings_otp_add_api, name="api-settings-otp-add"),
    path("settings/otp/confirm", settings_otp_confirm_api, name="api-settings-otp-confirm"),
    path("settings/otp/rename", settings_otp_rename_api, name="api-settings-otp-rename"),
    path("settings/otp/enable", settings_otp_enable_api, name="api-settings-otp-enable"),
    path("settings/otp/disable", settings_otp_disable_api, name="api-settings-otp-disable"),
    path("settings/otp/delete", settings_otp_delete_api, name="api-settings-otp-delete"),
    path("settings/avatar/upload", settings_avatar_upload_api, name="api-settings-avatar-upload"),
    path("settings/avatar/delete", settings_avatar_delete_api, name="api-settings-avatar-delete"),
    path(
        "settings/account-deletion/request",
        settings_account_deletion_request_api,
        name="api-settings-account-deletion-request",
    ),
    path(
        "settings/account-deletion/cancel",
        settings_account_deletion_cancel_api,
        name="api-settings-account-deletion-cancel",
    ),
    path(
        "settings/membership/<str:membership_type_code>/terminate",
        settings_membership_terminate_api,
        name="api-settings-membership-terminate",
    ),
    path(
        "email-tools/templates/detail",
        email_templates_detail_api,
        name="api-email-templates-detail",
    ),
    path(
        "email-tools/templates/<int:template_id>/content",
        email_template_content_api,
        name="api-email-template-content",
    ),
    path("email-tools/templates/new/editor", email_template_editor_api, name="api-email-template-editor-new"),
    path("email-tools/templates/<int:template_id>/editor", email_template_editor_api, name="api-email-template-editor"),
    path("email-tools/templates/create", email_template_edit_api, name="api-email-template-create"),
    path("email-tools/templates/<int:template_id>/edit", email_template_edit_api, name="api-email-template-edit"),
    path("email-tools/templates/<int:template_id>/delete", email_template_delete_api, name="api-email-template-delete"),
    path(
        "email-tools/templates/render-preview",
        email_template_render_preview,
        name="api-email-template-render-preview",
    ),
    path(
        "email-tools/images/detail",
        email_images_detail_api,
        name="api-email-images-detail",
    ),
    path("email-tools/images/upload", email_images_upload_api, name="api-email-images-upload"),
    path("email-tools/images/delete", email_images_delete_api, name="api-email-images-delete"),
    path("email-tools/send-mail/detail", send_mail_detail_api, name="api-send-mail-detail"),
    path("email-tools/send-mail/recipients", send_mail_recipients_api, name="api-send-mail-recipients"),
    path("email-tools/send-mail/send", send_mail_send_api, name="api-send-mail-send"),
    path("email-tools/send-mail/render-preview", send_mail_render_preview, name="api-send-mail-render-preview"),
    path("email-tools/send-mail/attachments", send_mail_attachments_upload, name="api-send-mail-attachments"),
    path(
        "organizations/<int:organization_id>/membership/request/detail",
        views_membership.membership_request_form_detail_api,
        name="api-organization-membership-request-form-detail",
    ),
    path(
        "membership/requests/<int:pk>/detail",
        views_membership.membership_request_detail_api,
        name="api-membership-request-detail",
    ),
    path(
        "membership/request/<int:pk>/approve",
        views_membership.membership_request_approve_api,
        name="api-membership-request-approve",
    ),
    path(
        "membership/request/<int:pk>/approve-on-hold",
        views_membership.membership_request_approve_on_hold_api,
        name="api-membership-request-approve-on-hold",
    ),
    path(
        "membership/request/<int:pk>/reject",
        views_membership.membership_request_reject_api,
        name="api-membership-request-reject",
    ),
    path(
        "membership/request/<int:pk>/rfi",
        views_membership.membership_request_rfi_api,
        name="api-membership-request-rfi",
    ),
    path(
        "membership/request/<int:pk>/ignore",
        views_membership.membership_request_ignore_api,
        name="api-membership-request-ignore",
    ),
    path(
        "membership/request/<int:pk>/reopen",
        views_membership.membership_request_reopen_api,
        name="api-membership-request-reopen",
    ),
    path(
        "membership/request/<int:pk>/write-email",
        views_membership.membership_request_write_email_api,
        name="api-membership-request-write-email",
    ),
    path(
        "membership/request/<int:pk>/rescind",
        views_membership.membership_request_rescind_api,
        name="api-membership-request-rescind",
    ),
    path(
        "membership/request/<int:pk>/resubmit",
        views_membership.membership_request_resubmit_api,
        name="api-membership-request-resubmit",
    ),
    path(
        "membership/request/submit",
        views_membership.membership_request_submit_api,
        name="api-membership-request-submit",
    ),
    path(
        "organizations/<int:organization_id>/membership/request/submit",
        views_membership.membership_request_submit_api,
        name="api-organization-membership-request-submit",
    ),
    path(
        "membership/<int:membership_id>/update",
        views_membership.membership_update_api,
        name="api-membership-update",
    ),
    path(
        "membership/<int:membership_id>/terminate",
        views_membership.membership_terminate_api,
        name="api-membership-terminate",
    ),
    path(
        "organizations/claim/<str:token>",
        organization_claim_api,
        name="api-organization-claim",
    ),
    path(
        "organizations/<int:organization_id>/sponsorship/<str:membership_type_code>/invoice/regenerate",
        organization_sponsorship_invoice_regenerate_api,
        name="api-organization-sponsorship-invoice-regenerate",
    ),
    path(
        "organizations/<int:organization_id>/delete",
        organization_delete_api,
        name="api-organization-delete",
    ),
    path(
        "organizations/create/detail",
        organization_form_detail_api,
        name="api-organization-create-detail",
    ),
    path(
        "organizations/create",
        organization_create_api,
        name="api-organization-create",
    ),
    path(
        "organizations/<int:organization_id>/edit/detail",
        organization_form_detail_api,
        name="api-organization-edit-detail",
    ),
    path(
        "organizations/<int:organization_id>/edit",
        organization_edit_api,
        name="api-organization-edit",
    ),
    path(
        "membership/requests/bulk",
        views_membership.membership_requests_bulk_api,
        name="api-membership-requests-bulk",
    ),
    path(
        "membership/requests/pending",
        views_membership.membership_requests_pending_api,
        name="api-membership-requests-pending",
    ),
    path(
        "membership/requests/on-hold",
        views_membership.membership_requests_on_hold_api,
        name="api-membership-requests-on-hold",
    ),
    path(
        "membership/audit-log/detail",
        membership_audit_log_detail_api,
        name="api-membership-audit-log-detail",
    ),
    path("membership/minutes", membership_minutes_api, name="api-membership-minutes"),
    path(
        "membership/sponsors",
        views_membership.membership_sponsors_api,
        name="api-membership-sponsors",
    ),
    path(
        "membership/notes/<int:pk>/summary",
        views_membership.membership_notes_summary_api,
        name="api-membership-request-notes-summary",
    ),
    path(
        "membership/notes/<int:pk>",
        views_membership.membership_notes_api,
        name="api-membership-request-notes",
    ),
    path(
        "membership/notes/aggregate/summary",
        views_membership.membership_notes_summary_api,
        name="api-membership-notes-aggregate-summary",
    ),
    path(
        "membership/notes/aggregate",
        views_membership.membership_notes_api,
        name="api-membership-notes-aggregate",
    ),
    path(
        "membership/requests/<int:pk>/notes/add",
        views_membership.membership_notes_add_api,
        name="api-membership-request-notes-add",
    ),
    path(
        "membership/notes/aggregate/add",
        views_membership.membership_notes_add_api,
        name="api-membership-notes-aggregate-add",
    ),
    # Account Invitations API endpoints
    path(
        "membership/invitations/pending/detail",
        account_invitations_pending_detail_api,
        name="api-account-invitations-pending-detail",
    ),
    path(
        "membership/invitations/accepted/detail",
        account_invitations_accepted_detail_api,
        name="api-account-invitations-accepted-detail",
    ),
    path(
        "membership/invitations/refresh",
        account_invitations_refresh_api,
        name="api-account-invitations-refresh",
    ),
    path(
        "membership/invitations/<int:pk>/resend",
        account_invitations_resend_api,
        name="api-account-invitations-resend",
    ),
    path(
        "membership/invitations/<int:pk>/dismiss",
        account_invitations_dismiss_api,
        name="api-account-invitations-dismiss",
    ),
    path(
        "membership/invitations/bulk",
        account_invitations_bulk_api,
        name="api-account-invitations-bulk",
    ),
    path(
        "membership/invitations/upload",
        account_invitations_upload_api,
        name="api-account-invitations-upload",
    ),
    path(
        "membership/invitations/send",
        account_invitations_send_api,
        name="api-account-invitations-send",
    ),
    # Stats API endpoints
    path("stats/membership/today", stats_membership_today_api, name="api-stats-membership-today"),
    path("stats/membership/renewals", stats_membership_renewals_api, name="api-stats-membership-renewals"),
    path("stats/membership/period", stats_membership_period_api, name="api-stats-membership-period"),
    path("stats/membership/accounts", stats_membership_accounts_api, name="api-stats-membership-accounts"),
    path(
        "stats/membership/summary/detail",
        stats_membership_summary_api,
        name="api-stats-membership-summary-detail",
    ),
    path(
        "stats/membership/charts/composition/detail",
        stats_membership_composition_charts_detail_api,
        name="api-stats-membership-composition-charts-detail",
    ),
    path(
        "stats/membership/charts/trends/detail",
        stats_membership_trends_charts_detail_api,
        name="api-stats-membership-trends-charts-detail",
    ),
    path(
        "stats/membership/charts/active-memberships/detail",
        stats_membership_active_memberships_chart_detail_api,
        name="api-stats-membership-active-memberships-chart-detail",
    ),
    path(
        "stats/membership/charts/retention/detail",
        stats_membership_retention_chart_detail_api,
        name="api-stats-membership-retention-chart-detail",
    ),
]
