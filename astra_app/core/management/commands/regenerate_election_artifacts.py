from typing import override

from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from core.elections_services.exports import persist_public_ballots_file
from core.models import Election

# Ballots are final from close on, so the file exists for both statuses.
_FINISHED_STATUSES = (Election.Status.closed, Election.Status.tallied)


def _artifact_missing(election: Election) -> bool:
    name = election.public_ballots_file.name
    return not (name and default_storage.exists(name))


class Command(BaseCommand):
    help = (
        "Rebuild the stored public ballots file of closed and tallied elections from the database. "
        "Without arguments, only elections whose file is missing from storage are rebuilt. "
        "The audit export is served live and has no stored file."
    )

    @override
    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "election_ids",
            nargs="*",
            type=int,
            help="Rebuild these elections even if their file exists (they must be closed or tallied).",
        )

    @override
    def handle(self, *args, **options) -> None:
        election_ids: list[int] = options["election_ids"]
        finished = Election.objects.filter(status__in=_FINISHED_STATUSES)

        if election_ids:
            elections = list(finished.filter(pk__in=election_ids))
            unknown = sorted(set(election_ids) - {election.pk for election in elections})
            if unknown:
                raise CommandError(f"Not closed or tallied elections: {', '.join(map(str, unknown))}")
        else:
            elections = [election for election in finished if _artifact_missing(election)]

        for election in elections:
            persist_public_ballots_file(election=election)
            self.stdout.write(f"Rebuilt artifacts for election {election.pk}")
        self.stdout.write(f"{len(elections)} election(s) rebuilt")
