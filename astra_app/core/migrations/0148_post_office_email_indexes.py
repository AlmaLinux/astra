from django.db import migrations

# django-post-office owns `post_office_email`, so Django cannot AddIndex on it from `core`.
# CONCURRENTLY keeps the table writable while the indexes build (it cannot run in a transaction).
#  - message_id: looked up on every sent message and every SES webhook event (core.ses_signals).
#  - context -> 'election_id': used by scrub_election_emails; the expression must match the
#    `context__election_id` lookup exactly for the planner to use the index.


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("core", "0147_update_election_email_templates_for_algorithm_2"),
        ("post_office", "0014_alter_email_recipient_delivery_status_and_more"),
    ]

    operations = [
        migrations.RunSQL(
            sql="CREATE INDEX CONCURRENTLY IF NOT EXISTS post_office_email_message_id_idx ON post_office_email (message_id)",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS post_office_email_message_id_idx",
        ),
        migrations.RunSQL(
            sql=(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS post_office_email_election_id_idx "
                "ON post_office_email ((context -> 'election_id'))"
            ),
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS post_office_email_election_id_idx",
        ),
    ]
