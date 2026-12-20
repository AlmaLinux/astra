from __future__ import annotations

from django.db import migrations


class Migration(migrations.Migration):
    # Migrations must not write to FreeIPA, so this is a no-op; the startup sync (core.startup)
    # creates the Code of Conduct agreement when it is missing.
    dependencies = [
        ("core", "0049_fix_membership_reason_email_escaping"),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, migrations.RunPython.noop),
    ]
