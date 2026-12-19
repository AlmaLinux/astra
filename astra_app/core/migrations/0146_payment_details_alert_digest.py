from typing import Any

from django.conf import settings
from django.db import migrations

# The alert is now also sent when an invoice is rendered, and names the version of the file.
_OLD_INTRO = "The daily check of the bank details printed on sponsorship invoices"
_NEW_INTRO = "A check of the bank details printed on sponsorship invoices"
_OLD_PLAIN = "Sponsors pay to whatever this file says."
_NEW_PLAIN = "{% if digest %}Digest of the file (sha256 prefix): {{ digest }}\n\n{% endif %}" + _OLD_PLAIN
_NEW_HTML = "{% if digest %}<p>Digest of the file (sha256 prefix): <code>{{ digest }}</code></p>\n{% endif %}"
_HTML_MARKER = "<p>Sponsors pay to whatever this file says."


def _edit(apps: Any, *, forwards: bool) -> None:
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")
    for template in EmailTemplate.objects.filter(
        name=settings.SPONSORSHIP_INVOICE_PAYMENT_DETAILS_ALERT_EMAIL_TEMPLATE_NAME
    ):
        content, html = template.content, template.html_content
        if forwards:
            # Staff may have rewritten the template; leave it alone unless it is still ours.
            if "{{ digest }}" in content + html:
                continue
            content = content.replace(_OLD_INTRO, _NEW_INTRO).replace(_OLD_PLAIN, _NEW_PLAIN)
            html = html.replace(_OLD_INTRO, _NEW_INTRO).replace(_HTML_MARKER, _NEW_HTML + _HTML_MARKER)
        else:
            content = content.replace(_NEW_INTRO, _OLD_INTRO).replace(_NEW_PLAIN, _OLD_PLAIN)
            html = html.replace(_NEW_INTRO, _OLD_INTRO).replace(_NEW_HTML + _HTML_MARKER, _HTML_MARKER)
        template.content, template.html_content = content, html
        template.save(update_fields=["content", "html_content"])


def add_digest(apps: Any, schema_editor: Any) -> None:
    _edit(apps, forwards=True)


def remove_digest(apps: Any, schema_editor: Any) -> None:
    _edit(apps, forwards=False)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0145_paymentdetailsbaseline"),
    ]

    operations = [
        migrations.RunPython(add_digest, remove_digest),
    ]
