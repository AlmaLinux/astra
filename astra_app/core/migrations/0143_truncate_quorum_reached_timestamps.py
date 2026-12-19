import datetime

from django.db import migrations
from django.db.models.functions import TruncDay


def truncate_closed_election_quorum_reached(apps, schema_editor) -> None:
    """Apply today's close-time truncation to elections that closed before it.

    The exact moment quorum was reached, next to the ballot_submitted rows that only keep a date,
    would narrow down whose ballot tipped it.
    """
    Election = apps.get_model("core", "Election")
    AuditLogEntry = apps.get_model("core", "AuditLogEntry")

    closed_ids = Election.objects.filter(status__in=["closed", "tallied"]).values_list("id", flat=True)
    AuditLogEntry.objects.filter(election_id__in=closed_ids, event_type="quorum_reached").update(
        timestamp=TruncDay("timestamp", tzinfo=datetime.UTC)
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0142_election_freeze_and_supersession_checks"),
    ]

    operations = [
        migrations.RunPython(truncate_closed_election_quorum_reached, migrations.RunPython.noop),
    ]
