from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0134_auditlogentry_rekor_failure_count_and_single_quorum"),
    ]

    operations = [
        # Existing rows get version 1: they keep the genesis rule they were started with.
        migrations.AddField(
            model_name="election",
            name="chain_version",
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="election",
            name="config_manifest",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
