from django.db import migrations, models


class Migration(migrations.Migration):
    # No duplicate cleanup (unlike 0134): an election_started entry is attested and anchors the
    # ballot chain, so a duplicate must fail this migration for a human to look at, not be deleted.
    dependencies = [
        ("core", "0143_truncate_quorum_reached_timestamps"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="auditlogentry",
            constraint=models.UniqueConstraint(
                condition=models.Q(("event_type", "election_started")),
                fields=("election",),
                name="audit_one_election_started_per_election",
            ),
        ),
    ]
