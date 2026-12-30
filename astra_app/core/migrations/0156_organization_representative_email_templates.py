from typing import Any

from django.conf import settings
from django.db import migrations

_SIGN_OFF_TEXT = "-- The AlmaLinux Team\n"
_SIGN_OFF_HTML = "<p><em>The AlmaLinux Team</em></p>\n{% endblock %}"

_ADDED = {
    "description": "Tells somebody that they now represent an organization",
    "subject": "You now represent {{ organization_name }}",
    "content": (
        "Hello {{ full_name|default:username }},\n\n"
        "You now represent **{{ organization_name }}** at the AlmaLinux OS Foundation: you vote and sign for this "
        "organization.\n\n"
        "[Open the organization's page]({{ organization_url }})\n\n"
        "If you have any questions, just reply to this email.\n\n" + _SIGN_OFF_TEXT
    ),
    "html_content": (
        '{% extends "email-layout" %}{% block content %}\n'
        "<p>Hello {{ full_name|default:username }},</p>\n"
        "<p>You now represent <strong>{{ organization_name }}</strong> at the AlmaLinux OS Foundation: you vote and "
        "sign for this organization.</p>\n"
        '<p><a href="{{ organization_url }}">Open the organization\'s page</a></p>\n'
        "<p>If you have any questions, just reply to this email.</p>\n" + _SIGN_OFF_HTML
    ),
}

_REMOVED = {
    "description": "Tells somebody that they no longer represent an organization",
    "subject": "You no longer represent {{ organization_name }}",
    "content": (
        "Hello {{ full_name|default:username }},\n\n"
        "You no longer represent **{{ organization_name }}** at the AlmaLinux OS Foundation.\n\n"
        "If that is a surprise, write to the Membership Committee at {{ membership_committee_email }}.\n\n"
        + _SIGN_OFF_TEXT
    ),
    "html_content": (
        '{% extends "email-layout" %}{% block content %}\n'
        "<p>Hello {{ full_name|default:username }},</p>\n"
        "<p>You no longer represent <strong>{{ organization_name }}</strong> at the AlmaLinux OS Foundation.</p>\n"
        "<p>If that is a surprise, write to the Membership Committee at "
        '<a href="mailto:{{ membership_committee_email }}">{{ membership_committee_email }}</a>.</p>\n'
        + _SIGN_OFF_HTML
    ),
}


def create_templates(apps: Any, schema_editor: Any) -> None:
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")
    for name, defaults in (
        (settings.ORGANIZATION_REPRESENTATIVE_ADDED_EMAIL_TEMPLATE_NAME, _ADDED),
        (settings.ORGANIZATION_REPRESENTATIVE_REMOVED_EMAIL_TEMPLATE_NAME, _REMOVED),
    ):
        EmailTemplate.objects.update_or_create(name=name, defaults=defaults)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0155_election_email_phone_layout"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [
        # Unapplied as a no-op: an unused template is harmless, and deleting through historical models fails.
        migrations.RunPython(create_templates, migrations.RunPython.noop),
    ]
