from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0125_membership_domain_cleanup"),
    ]

    operations = [
        # Every request came from user settings, so the column never told requests apart.
        migrations.RemoveField(
            model_name="accountdeletionrequest",
            name="request_source",
        ),
    ]
