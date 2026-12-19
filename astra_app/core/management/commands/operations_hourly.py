from typing import override

from core.operations import OperationJobs, OperationsCommand


class Command(OperationsCommand):
    help = "Run hourly membership mirror validation, election lifecycle automation and rate-limit cleanup."

    @override
    def jobs(self, *, force: bool, dry_run: bool) -> OperationJobs:
        return (
            ("membership_mirror_validation", {"force": force, "dry_run": dry_run}),
            ("election_lifecycle_automation", {"dry_run": dry_run}),
            ("purge_rate_limit_counters", {}),
        )
