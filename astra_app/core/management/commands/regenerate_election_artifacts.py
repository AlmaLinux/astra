from typing import override

from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from core.elections_services import persist_public_election_artifacts
from core.models import Election


def _artifacts_missing(election: Election) -> bool:
    names = [election.public_ballots_file.name, election.public_audit_file.name]
    return not all(name and default_storage.exists(name) for name in names)


class Command(BaseCommand):
    help = (
        "Rebuild the published ballots and audit files of tallied elections from the database. "
        "Without arguments, only elections whose files are missing from storage are rebuilt."
    )

    @override
    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "election_ids",
            nargs="*",
            type=int,
            help="Rebuild these elections even if their files exist (they must be tallied).",
        )

    @override
    def handle(self, *args, **options) -> None:
        election_ids: list[int] = options["election_ids"]
        tallied = Election.objects.filter(status=Election.Status.tallied)

        if election_ids:
            elections = list(tallied.filter(pk__in=election_ids))
            unknown = sorted(set(election_ids) - {election.pk for election in elections})
            if unknown:
                raise CommandError(f"Not tallied elections: {', '.join(map(str, unknown))}")
        else:
            elections = [election for election in tallied if _artifacts_missing(election)]

        for election in elections:
            persist_public_election_artifacts(election=election)
            self.stdout.write(f"Rebuilt artifacts for election {election.pk}")
        self.stdout.write(f"{len(elections)} election(s) rebuilt")
