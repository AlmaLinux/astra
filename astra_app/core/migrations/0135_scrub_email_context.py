from django.db import migrations

# Frozen copy of the keys that are ever read back from Email.context (see
# core.templated_email.PERSISTED_CONTEXT_KEYS), plus the two stamps added after rendering.
_KEPT_KEYS = frozenset(
    {
        "template_name",
        "send_mail_actor",
        "membership_type_code",
        "organization_id",
        "account_deletion_request_id",
        "election_id",
        "username",
    }
)


def scrub_email_context(apps, schema_editor) -> None:
    """Drop link secrets (reset URLs, invitation tokens, vote receipts) from already-sent mail."""
    Email = apps.get_model("post_office", "Email")
    batch = []
    for email in Email.objects.exclude(context__isnull=True).only("id", "context").iterator(chunk_size=1000):
        if not isinstance(email.context, dict) or _KEPT_KEYS.issuperset(email.context):
            continue
        email.context = {k: v for k, v in email.context.items() if k in _KEPT_KEYS}
        batch.append(email)
        if len(batch) >= 1000:
            Email.objects.bulk_update(batch, ["context"])
            batch = []
    if batch:
        Email.objects.bulk_update(batch, ["context"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0134_auditlogentry_rekor_failure_count_and_single_quorum"),
        ("post_office", "0014_alter_email_recipient_delivery_status_and_more"),
    ]

    operations = [
        # The dropped keys cannot be restored, so there is nothing to undo.
        migrations.RunPython(scrub_email_context, migrations.RunPython.noop),
    ]
