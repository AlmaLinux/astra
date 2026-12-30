from typing import Any

from django.conf import settings
from django.db import migrations

from core.migration_helpers.email_template_reword import Reword, reword_seeded_templates

_LAYOUT_TEMPLATE_NAME = "email-layout"
_REMINDER_TEMPLATE_NAME = "election-voting-reminder"

# Receipt codes, hashes and credentials have nowhere to break, so a phone would shrink the whole
# email to fit them. CSS wrapping adds no characters: they still copy in one piece.
_CONTENT_STYLE = ".content { font-family: Arial, Helvetica, sans-serif; font-size: 16px; line-height: 1.6; color: #000518;"
_CODE_STYLE = (
    ".content code { font-family: Consolas, Menlo, monospace; font-size: 14px; background-color: #f2f5f8; "
    "padding: 2px 4px; border-radius: 3px;"
)
_LAYOUT = (
    # `overflow-wrap` for long links; some clients only know `word-break`.
    Reword(old_html=f"{_CONTENT_STYLE} }}", new_html=f"{_CONTENT_STYLE} overflow-wrap: anywhere; word-break: break-word; }}"),
    Reword(old_html=f"{_CODE_STYLE} }}", new_html=f"{_CODE_STYLE} word-break: break-all; }}"),
)

_BUTTON_HTML = '<p><a class="button" href="{{ vote_url_with_credential_fragment }}">Open ballot</a></p>'
_LINK_TEXT = "[Open ballot]({{ vote_url_with_credential_fragment }})"


def _button_after(opening: str) -> Reword:
    html = f"{opening}: <strong>{{{{ election_name }}}}</strong>.</p>"
    text = f"{opening}: **{{{{ election_name }}}}**."
    return Reword(
        old_html=html,
        new_html=f"{html}\n{_BUTTON_HTML}",
        old_text=text,
        new_text=f"{text}\n\n{_LINK_TEXT}",
    )


def reword(apps: Any, schema_editor: Any) -> None:
    reword_seeded_templates(apps, [_LAYOUT_TEMPLATE_NAME], _LAYOUT)
    reword_seeded_templates(
        apps,
        [settings.ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME],
        [_button_after("We are pleased to invite you to participate in the upcoming election")],
    )
    reword_seeded_templates(
        apps,
        [_REMINDER_TEMPLATE_NAME],
        [_button_after("This is a friendly reminder that voting is currently open for the election")],
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0154_approval_email_details"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [migrations.RunPython(reword, migrations.RunPython.noop)]
