import re
from typing import Any

from django.db import migrations

# Any white space between the two: the template editor saves other line ends than the seed.
_REPEATED_HTML = re.compile(r"(<p>Hello {{ full_name }},</p>)\s*\1")
_REPEATED_TEXT = re.compile(r"(Hello {{ full_name }},)\s*\1")


def drop_repeated_greeting(apps: Any, schema_editor: Any) -> None:
    """Greet once in the email that verifies a changed address; an operator's other edits stay."""
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")
    for template in EmailTemplate.objects.filter(name="settings-email-validation"):
        template.html_content = _REPEATED_HTML.sub(r"\1", template.html_content)
        template.content = _REPEATED_TEXT.sub(r"\1", template.content)
        template.save(update_fields=["html_content", "content"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0156_organization_representative_email_templates"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [migrations.RunPython(drop_repeated_greeting, migrations.RunPython.noop)]
