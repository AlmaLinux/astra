from django.db import migrations

TEMPLATE_NAME = "account-security-change"


def create_template(apps, schema_editor) -> None:
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")
    EmailTemplate.objects.update_or_create(
        name=TEMPLATE_NAME,
        defaults={
            "description": "Notice that a security setting of the account changed; {{ change }} says which",
            "subject": "A security setting on your AlmaLinux account changed",
            "content": (
                "Hello {{ full_name|default:username }},\n\n"
                "{{ change }}\n\n"
                "If you made this change, you can ignore this email.\n\n"
                "If you did not, someone else may have access to your account. Reset your password right away "
                "and contact support.\n\n"
                "-- The AlmaLinux Team\n"
            ),
            "html_content": (
                '{% extends "email-layout" %}{% block content %}\n'
                "<p>Hello {{ full_name|default:username }},</p>\n"
                "<p>{{ change }}</p>\n"
                "<p>If you made this change, you can ignore this email.</p>\n"
                "<p>If you did not, someone else may have access to your account. Reset your password right away "
                "and contact support.</p>\n"
                "<p><em>The AlmaLinux Team</em></p>\n"
                "{% endblock %}"
            ),
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0128_organization_logo_keys"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [
        # Unapplied as a no-op: an unused template is harmless, and deleting through historical models fails.
        migrations.RunPython(create_template, migrations.RunPython.noop),
    ]
