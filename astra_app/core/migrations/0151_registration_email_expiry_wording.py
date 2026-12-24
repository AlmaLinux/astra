from typing import Any

from django.conf import settings
from django.db import migrations

# A registration is deleted soon after its link expires, so there is nothing to resend by then.
_OLD_SENTENCE = "If the link has expired, you can request a new verification email here:"
_NEW_SENTENCE = (
    "Shortly after this link expires, the registration is deleted and you will need to sign up again. "
    "Until it expires, you can have this email sent again:"
)


def reword_expiry_advice(apps: Any, schema_editor: Any) -> None:
    """Replace only the seeded sentence, leaving templates an operator has reworded."""
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")
    for template in EmailTemplate.objects.filter(name=settings.REGISTRATION_EMAIL_TEMPLATE_NAME):
        template.content = template.content.replace(_OLD_SENTENCE, _NEW_SENTENCE)
        template.html_content = template.html_content.replace(_OLD_SENTENCE, _NEW_SENTENCE)
        template.save(update_fields=["content", "html_content"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0150_disposable_email_domains"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [migrations.RunPython(reword_expiry_advice, migrations.RunPython.noop)]
