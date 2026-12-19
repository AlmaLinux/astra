from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0135_scrub_email_context'),
    ]

    operations = [
        migrations.AlterField(
            model_name='membershiplog',
            name='action',
            field=models.CharField(choices=[('requested', 'Requested'), ('on_hold', 'On Hold'), ('resubmitted', 'Resubmitted'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('ignored', 'Ignored'), ('reopened', 'Reopened'), ('rescinded', 'Rescinded'), ('representative_changed', 'Representative changed'), ('expiry_changed', 'Expiry changed'), ('dues_changed', 'Dues changed'), ('terminated', 'Terminated'), ('expired', 'Expired'), ('invoice_generated', 'Invoice generated'), ('invoice_regenerated', 'Invoice regenerated')], max_length=32),
        ),
    ]
