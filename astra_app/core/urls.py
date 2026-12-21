from django.contrib.staticfiles.storage import staticfiles_storage
from django.urls import include, path
from django.views.generic import RedirectView

from core import (
    views_account_invitations,
    views_elections,
    views_groups,
    views_health,
    views_mail_images,
    views_membership,
    views_organizations,
    views_send_mail,
    views_static,
    views_templated_email,
    views_users,
)
from core.views_membership.audit_log import membership_audit_log
from core.views_membership.minutes import membership_minutes
from core.views_membership.stats import membership_stats
from core.views_settings.email_validation import settings_email_validate
from core.views_settings.shell import settings_root

urlpatterns = [
    path("", views_users.home, name="home"),
    path("favicon.ico", RedirectView.as_view(url=staticfiles_storage.url("core/images/fav/favicon.ico"), permanent=True)),
    path("users/", views_users.users, name="users"),
    path("user/<str:username>/", views_users.user_profile, name="user-profile"),
    path("groups/", views_groups.groups, name="groups"),
    path("group/<str:name>/", views_groups.group_detail, name="group-detail"),
    path("group/<str:name>/edit/", views_groups.group_edit, name="group-edit"),

    path("organizations/", views_organizations.organizations, name="organizations"),
    path("organizations/create/", views_organizations.organization_create, name="organization-create"),
    path("organizations/claim/<str:token>/", views_organizations.organization_claim, name="organization-claim"),
    path("organization/<int:organization_id>/", views_organizations.organization_detail, name="organization-detail"),
    path(
        "organization/<int:organization_id>/invoice/<str:number>/",
        views_organizations.organization_sponsorship_invoice,
        name="organization-sponsorship-invoice",
    ),
    path(
        "organization/<int:organization_id>/membership/request/",
        views_membership.membership_request,
        name="organization-membership-request",
    ),
    path("organization/<int:organization_id>/edit/", views_organizations.organization_edit, name="organization-edit"),

    path("privacy-policy/", views_static.privacy_policy, name="privacy-policy"),
    path("agreements/<str:cn>/", views_static.agreement_detail, name="agreement-detail"),
    path("coc/", views_static.coc_redirect, name="coc"),
    path("robots.txt", views_static.robots_txt, name="robots-txt"),
    path(".well-known/security.txt", views_static.security_txt, name="security-txt"),

    path("elections/", views_elections.elections_list, name="elections"),
    path(
        "elections/reports/turnout/",
        views_elections.elections_turnout_report,
        name="elections-turnout-report",
    ),
    path("elections/algorithm/", views_elections.election_algorithm, name="election-algorithm"),
    path(
        "elections/algorithm/<str:version>/",
        views_elections.election_algorithm_version,
        name="election-algorithm-version",
    ),
    path("elections/ballot/verify/", views_elections.ballot_verify, name="ballot-verify"),
    path("elections/<int:election_id>/edit/", views_elections.election_edit, name="election-edit"),
    path("elections/<int:election_id>/", views_elections.election_detail, name="election-detail"),
    path("elections/<int:election_id>/vote/", views_elections.election_vote, name="election-vote"),

    path(
        "elections/<int:election_id>/public/ballots.json",
        views_elections.election_public_ballots,
        name="election-public-ballots",
    ),
    path(
        "elections/<int:election_id>/public/audit.json",
        views_elections.election_public_audit,
        name="election-public-audit",
    ),
    path(
        "elections/<int:election_id>/audit/",
        views_elections.election_audit_log,
        name="election-audit-log",
    ),

    path("email-tools/send-mail/", views_send_mail.send_mail, name="send-mail"),

    path(
        "email-tools/templates/",
        views_templated_email.email_templates,
        name="email-templates",
    ),
    path(
        "email-tools/templates/new/",
        views_templated_email.email_template_edit,
        name="email-template-create",
    ),
    path(
        "email-tools/templates/<int:template_id>/",
        views_templated_email.email_template_edit,
        name="email-template-edit",
    ),

    path("email-tools/images/", views_mail_images.email_images, name="email-images"),

    path("membership/request/", views_membership.membership_request, name="membership-request"),
    path("api/v1/", include("api_v1.urls")),
    path(
        "membership/request/<int:pk>/",
        views_membership.membership_request_detail,
        name="membership-request-detail",
    ),
    path(
        "membership/requests/<int:pk>/",
        views_membership.membership_request_detail_legacy_redirect,
        name="membership-request-detail-legacy",
    ),
    path("membership/requests/", views_membership.membership_requests, name="membership-requests"),
    path(
        "membership/account-invitations/",
        views_account_invitations.account_invitations_vue,
        name="account-invitations",
    ),
    path(
        "membership/account-invitations/upload/",
        views_account_invitations.account_invitations_upload,
        name="account-invitations-upload",
    ),

    path("membership/log/", membership_audit_log, name="membership-audit-log"),

    path("membership/stats/", membership_stats, name="membership-stats"),
    path("membership/sponsors/", views_membership.membership_sponsors_list, name="membership-sponsors"),

    path("membership/minutes/", membership_minutes, name="membership-minutes"),


    path("settings/", settings_root, name="settings"),
    path("settings/emails/validate/", settings_email_validate, name="settings-email-validate"),
    path("healthz", views_health.healthz, name="healthz"),
    path("readyz", views_health.readyz, name="readyz"),
]
