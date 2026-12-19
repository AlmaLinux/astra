from __future__ import annotations

from django.db import migrations


class Migration(migrations.Migration):
    # This used to delete every FreeIPA agreement (and with it every signature) and recreate
    # the Code of Conduct. Migrations must not write to FreeIPA, so it is now a no-op; the
    # startup sync (core.startup) creates the Code of Conduct agreement when it is missing.
    dependencies = [
        ("core", "0049_fix_membership_reason_email_escaping"),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, migrations.RunPython.noop),
    ]
