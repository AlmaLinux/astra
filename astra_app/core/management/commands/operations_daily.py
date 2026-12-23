from typing import override

from django.conf import settings

from core.operations import OperationJobs, OperationsCommand


class Command(OperationsCommand):
    help = (
        "Run the daily operations: expiration warnings, expired cleanup, "
        "team-leads sync, lifecycle cleanup, invitation refresh, disposable email list refresh, "
        "and session/mail housekeeping."
    )

    @override
    def jobs(self, *, force: bool, dry_run: bool) -> OperationJobs:
        # clearsessions and the mail cleanups have no dry-run mode, so a dry run must not call them.
        housekeeping: OperationJobs = (
            ()
            if dry_run
            else (
                ("clearsessions", {}),
                # post_office's own attachment sweep would also take those of runs not yet sent;
                # cleanup_mail_runs sweeps orphans right after, sparing them.
                ("cleanup_mail", {"days": settings.MAIL_RETENTION_DAYS}),
                ("cleanup_mail_runs", {"days": settings.MAIL_RETENTION_DAYS}),
            )
        )
        return (
            ("sponsorship_invoice_payment_details_check", {"dry_run": dry_run}),
            ("membership_expired_cleanup", {"force": force, "dry_run": dry_run}),
            ("membership_expiration_notifications", {"force": force, "dry_run": dry_run}),
            ("freeipa_membership_reconcile", {"report": True, "dry_run": dry_run}),
            ("freeipa_team_leads_sync", {"dry_run": dry_run}),
            ("selfservice_lifecycle_cleanup", {"dry_run": dry_run}),
            ("stageuser_cleanup", {"dry_run": dry_run}),
            ("account_invitations_refresh", {"dry_run": dry_run}),
            ("send_mail_attachments_cleanup", {"dry_run": dry_run}),
            ("disposable_email_domains_refresh", {"dry_run": dry_run}),
            *housekeeping,
        )
