import datetime

from django.db import migrations
from django.db.models.functions import TruncDay


def scrub_closed_election_runs(apps, schema_editor) -> None:
    """Apply today's close-time scrubs to elections that closed before them.

    Mail run recipients name the voters of start and reminder runs, in an order that followed the
    shuffled credentials; the private ballot_submitted rows keep each ballot's exact time.
    """
    Election = apps.get_model("core", "Election")
    MailRunRecipient = apps.get_model("core", "MailRunRecipient")
    AuditLogEntry = apps.get_model("core", "AuditLogEntry")

    closed_ids = list(Election.objects.filter(status__in=["closed", "tallied"]).values_list("id", flat=True))
    MailRunRecipient.objects.filter(
        run__kind__in=["start", "reminder"], run__scope__in=[str(election_id) for election_id in closed_ids]
    ).update(recipient={})
    AuditLogEntry.objects.filter(election_id__in=closed_ids, event_type="ballot_submitted").update(
        timestamp=TruncDay("timestamp", tzinfo=datetime.UTC)
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0139_freeipa_name_fields_lowercase_constraints"),
    ]

    operations = [
        migrations.RunPython(scrub_closed_election_runs, migrations.RunPython.noop),
    ]
