from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0131_ballot_allow_created_at_coarsening"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="election",
            name="public_audit_file",
        ),
    ]
