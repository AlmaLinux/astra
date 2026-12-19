from django.db import migrations, models
from django.db.migrations.state import StateApps


def delete_duplicate_quorum_reached(apps: StateApps, schema_editor: object) -> None:
    """Keep the earliest quorum_reached row of each election so the unique constraint can be added."""
    AuditLogEntry = apps.get_model("core", "AuditLogEntry")
    first_ids = {
        election_id: first_id
        for election_id, first_id in AuditLogEntry.objects.filter(event_type="quorum_reached")
        .values_list("election_id")
        .annotate(first_id=models.Min("id"))
    }
    AuditLogEntry.objects.filter(event_type="quorum_reached").exclude(id__in=first_ids.values()).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0133_mail_run"),
    ]

    operations = [
        migrations.AddField(
            model_name="auditlogentry",
            name="rekor_failure_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.RunPython(delete_duplicate_quorum_reached, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="auditlogentry",
            constraint=models.UniqueConstraint(
                condition=models.Q(("event_type", "quorum_reached")),
                fields=("election",),
                name="audit_one_quorum_reached_per_election",
            ),
        ),
    ]
