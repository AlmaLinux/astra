from typing import override

from core.operations import OperationJobs, OperationsCommand


class Command(OperationsCommand):
    help = (
        "Run hourly membership mirror validation, election lifecycle automation, "
        "and abandoned registration and rate-limit cleanup."
    )

    @override
    def jobs(self, *, force: bool, dry_run: bool) -> OperationJobs:
        return (
            # --fix recovers requests whose submit-time receiver failed to create a validation row
            # (it only logs). The command refuses --fix together with --dry-run.
            ("membership_mirror_validation", {"force": force, "dry_run": dry_run, "fix": not dry_run}),
            ("election_lifecycle_automation", {"dry_run": dry_run}),
            # Hourly, so an abandoned registration does not hold its username and email for another day.
            ("stageuser_cleanup", {"dry_run": dry_run}),
            # No dry-run mode, so a dry run must not call it.
            *(() if dry_run else (("purge_rate_limit_counters", {}),)),
        )
