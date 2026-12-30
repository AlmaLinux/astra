from typing import Any

from django.conf import settings
from django.db import migrations

from core.migration_helpers.email_template_reword import Reword, reword_seeded_templates

# The address an email change replaced no longer receives password resets.
_ADVICE = Reword(
    old_html="Reset your password right away and contact support.",
    new_html=(
        '{% if sent_to_replaced_address %}<a href="{{ support_url }}">Contact support</a> right away; '
        "a password reset won't reach you at this address any more."
        '{% else %}<a href="{{ password_reset_url }}">Reset your password</a> right away and '
        '<a href="{{ support_url }}">contact support</a>.{% endif %}'
    ),
    old_text="Reset your password right away and contact support.",
    new_text=(
        "{% if sent_to_replaced_address %}[Contact support]({{ support_url }}) right away; "
        "a password reset won't reach you at this address any more."
        "{% else %}[Reset your password]({{ password_reset_url }}) right away and "
        "[contact support]({{ support_url }}).{% endif %}"
    ),
)


def reword(apps: Any, schema_editor: Any) -> None:
    reword_seeded_templates(apps, [settings.ACCOUNT_SECURITY_CHANGE_EMAIL_TEMPLATE_NAME], [_ADVICE])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0152_browser_approval_email_template"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [migrations.RunPython(reword, migrations.RunPython.noop)]
