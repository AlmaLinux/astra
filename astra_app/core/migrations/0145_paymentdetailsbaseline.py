from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0144_auditlogentry_single_election_started'),
    ]

    operations = [
        migrations.CreateModel(
            name='PaymentDetailsBaseline',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('sha256', models.CharField(blank=True, default='', max_length=64)),
                ('alerted_sha256', models.CharField(blank=True, default='', max_length=64)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
