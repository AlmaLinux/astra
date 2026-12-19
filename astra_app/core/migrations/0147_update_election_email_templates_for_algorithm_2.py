from __future__ import annotations

from typing import Any

from django.db import migrations

from core.migration_helpers.email_template_text import text_from_html

_KEEP_EMAIL_LINE = "<li>Keep this email if you want to verify your ballot after the election.</li>"
_DO_NOT_SHARE_LINE = "<li><strong>Do not share your credential.</strong></li>"

# For each template, (text an earlier migration shipped, its new wording). A template is changed only
# when every shipped line is still there; an admin's edit to any of them leaves the whole template alone.
_REWORDINGS: dict[str, list[tuple[str, str]]] = {
    "election-vote-receipt": [
        (
            "<p><strong>The election closes: {{ election_end_datetime }}</strong></p>",
            "<p><strong>Voting is scheduled to end: {{ election_end_datetime }}</strong></p>",
        ),
        (
            "<p>Please save the ballot receipt code and the submission nonce if you want to verify your vote later. "
            "Together, they let you confirm that the system recorded your ballot correctly.</p>",
            "<p>Keep this email, your voting credential email and a note of the ranking you submitted. "
            "Together they let you check later, on your own computer, that your ballot was stored and counted "
            "exactly as you cast it.</p>",
        ),
        (
            "<li>After the election is closed and tallied, <strong>all anonymized ballots and receipts will be "
            "published</strong>.</li>\n"
            "<li>You may then look for your ballot receipt code in the published list to confirm that your ballot "
            "was included in the final count.</li>",
            "<li>When the election is closed, all ballots are published without voter names, each with its receipt "
            "code, ranking and vote weight.</li>\n"
            "<li>You can then look up your receipt code in the published list, or use the verification page "
            "above.</li>",
        ),
        (
            "<li>Ballots are published without voter identities.</li>",
            "<li>Ballots are published without voter identities. Each ballot is published with its vote weight so "
            "that anyone can recount the result. A ballot with an uncommon weight, such as a sponsor's, may be "
            "traceable to that sponsor's representative.</li>",
        ),
        (
            "<li>The system provides transparency and individual verification, but it does not prevent voters from "
            "voluntarily sharing their ballot receipt code.</li>",
            "<li>Anyone you give your receipt details and ranking to can confirm how you voted. Keep them to "
            "yourself.</li>",
        ),
    ],
    "election-concluded": [
        (
            "<p>As part of the election process, all anonymized ballots and ballot receipts have been published. "
            "If you saved your ballot receipt code and submission nonce, you may use them to confirm that your "
            "ballot was included in the final count.</p>",
            "<p>All ballots have been published without voter names, together with a step-by-step record of the "
            "count. If you kept your receipt email, your voting credential and a note of your ranking, you can "
            "confirm that your ballot was counted exactly as you cast it.</p>",
        ),
    ],
    "election-voting-credential": [(_DO_NOT_SHARE_LINE, f"{_DO_NOT_SHARE_LINE}\n{_KEEP_EMAIL_LINE}")],
    "election-voting-reminder": [(_DO_NOT_SHARE_LINE, f"{_DO_NOT_SHARE_LINE}\n{_KEEP_EMAIL_LINE}")],
}


def update_election_email_templates(apps: Any, schema_editor: Any) -> None:
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")

    for name, rewordings in _REWORDINGS.items():
        template = EmailTemplate.objects.filter(name=name).first()
        if template is None:
            continue

        html = str(template.html_content or "")
        pending = [(old, new) for old, new in rewordings if new not in html]
        if not pending:
            continue
        if any(old not in html for old, _new in pending):
            print(f"Left the {name} email template alone: it has been edited since it was shipped.")
            continue

        for old, new in pending:
            html = html.replace(old, new)
        template.html_content = html
        template.content = text_from_html(html)
        template.save(update_fields=["html_content", "content"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0146_payment_details_alert_digest"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [
        migrations.RunPython(update_election_email_templates, migrations.RunPython.noop),
    ]
