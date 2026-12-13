from django.db import migrations, models

# token_email_context now renders valid_until_utc as "Mar 06, 2026 14:00 (UTC)", which names
# the zone itself; the seeded templates appended one more "UTC" after it.
_OLD_VALID_UNTIL = "{{ valid_until_utc }} UTC"
_NEW_VALID_UNTIL = "{{ valid_until_utc }}"


def lowercase_representatives(apps, schema_editor) -> None:
    """Representatives are compared with lowercase FreeIPA session usernames; rows typed with
    capitals never matched their own representative."""
    Organization = apps.get_model("core", "Organization")
    for organization in Organization.objects.exclude(representative="").only("pk", "representative"):
        normalized = organization.representative.strip().lower()
        if normalized != organization.representative:
            Organization.objects.filter(pk=organization.pk).update(representative=normalized)


def drop_duplicated_utc_suffix(apps, schema_editor) -> None:
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")
    for template in EmailTemplate.objects.filter(
        models.Q(content__contains=_OLD_VALID_UNTIL) | models.Q(html_content__contains=_OLD_VALID_UNTIL)
    ):
        template.content = template.content.replace(_OLD_VALID_UNTIL, _NEW_VALID_UNTIL)
        template.html_content = template.html_content.replace(_OLD_VALID_UNTIL, _NEW_VALID_UNTIL)
        template.save(update_fields=["content", "html_content"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0124_organization_sponsorship_renewal_approved_email_template"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [
        migrations.RunPython(lowercase_representatives, migrations.RunPython.noop),
        migrations.RunPython(drop_duplicated_utc_suffix, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="membershipterminationfeedback",
            name="trigger_source",
        ),
        migrations.AlterField(
            model_name="accountdeletionrequest",
            name="request_source",
            field=models.CharField(
                choices=[("user_settings", "User settings")],
                default="user_settings",
                max_length=32,
            ),
        ),
    ]
