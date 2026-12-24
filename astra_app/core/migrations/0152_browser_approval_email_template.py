from typing import Any

from django.db import migrations

TEMPLATE_NAME = "browser-approval"


def create_template(apps: Any, schema_editor: Any) -> None:
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")
    EmailTemplate.objects.update_or_create(
        name=TEMPLATE_NAME,
        defaults={
            "description": "Link that approves a browser to sign in to a blocked account",
            "subject": "Approve a browser for your AlmaLinux account",
            "content": (
                "Hello {{ full_name|default:username }},\n\n"
                "Someone asked to approve a browser to sign in to your AlmaLinux account. If that was you, open this "
                "link in the browser you want to sign in from (valid for about {{ ttl_minutes }} minutes, until "
                "{{ valid_until_utc }}):\n"
                "{{ approval_url }}\n\n"
                "Your password stays the same, and you still need it to sign in.\n\n"
                "If you did not ask for this, ignore this email and do not forward the link.\n\n"
                "-- The AlmaLinux Team\n"
            ),
            "html_content": (
                '{% extends "email-layout" %}{% block content %}\n'
                "<p>Hello {{ full_name|default:username }},</p>\n"
                "<p>Someone asked to approve a browser to sign in to your AlmaLinux account. If that was you, open "
                "this link in the browser you want to sign in from (valid for about {{ ttl_minutes }} minutes, until "
                "{{ valid_until_utc }}):</p>\n"
                '<p><a href="{{ approval_url }}">Approve this browser</a></p>\n'
                "<p>Your password stays the same, and you still need it to sign in.</p>\n"
                "<p>If you did not ask for this, ignore this email and do not forward the link.</p>\n"
                "<p><em>The AlmaLinux Team</em></p>\n"
                "{% endblock %}"
            ),
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0151_registration_email_expiry_wording"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [
        # Unapplied as a no-op: an unused template is harmless, and deleting through historical models fails.
        migrations.RunPython(create_template, migrations.RunPython.noop),
    ]
