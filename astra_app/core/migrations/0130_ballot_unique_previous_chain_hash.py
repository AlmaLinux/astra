from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0129_account_security_change_email_template"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="ballot",
            constraint=models.UniqueConstraint(
                fields=("election", "previous_chain_hash"),
                name="uniq_ballot_election_previous_chain_hash",
            ),
        ),
    ]
