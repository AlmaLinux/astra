from typing import Any

from django.conf import settings
from django.db import migrations

from core.migration_helpers.email_template_reword import Reword, reword_seeded_templates

# The end is left out for a membership without one, the whole sentence when the template is sent by hand.
_TERM = "{{ membership_start_date }}{% if membership_end_date %} to {{ membership_end_date }}{% endif %}"
_FIND_IT = ", and you can find it on "
_PROFILE_LINK_HTML = '<a href="{{ membership_url }}">your profile</a> any time you like.'
_PROFILE_LINK_TEXT = "[your profile]({{ membership_url }}) any time you like."
_PAGE_LINK_HTML = '<a href="{{ membership_url }}">the organization\'s page</a> any time you like.'
_PAGE_LINK_TEXT = "[the organization's page]({{ membership_url }}) any time you like."

_USER = "Your {{ membership_type }} membership runs from " + _TERM + _FIND_IT
_ORGANIZATION = "The {{ membership_type }} membership for {{ organization_name }} runs from " + _TERM + _FIND_IT
# Its own flag: a preview prints a placeholder for any variable it shows, such as the organization's name.
_EITHER = "{%% if membership_held_by_organization %%}%s{%% else %%}%s{%% endif %%}"


def _sentence_after(seeded: str, *, html: str, text: str) -> Reword:
    opening, closing = " {% if membership_start_date %}", "{% endif %}"
    return Reword(
        old_html=seeded,
        new_html=f"{seeded}{opening}{html}{closing}",
        old_text=seeded,
        new_text=f"{seeded}{opening}{text}{closing}",
    )


def _user_or_organization_sentence_after(seeded: str) -> Reword:
    return _sentence_after(
        seeded,
        html=_EITHER % (_ORGANIZATION + _PAGE_LINK_HTML, _USER + _PROFILE_LINK_HTML),
        text=_EITHER % (_ORGANIZATION + _PAGE_LINK_TEXT, _USER + _PROFILE_LINK_TEXT),
    )


def _same_in_both(old: str, new: str) -> Reword:
    return Reword(old_html=old, new_html=new, old_text=old, new_text=new)


# `full_name` is the username for someone without a name.
_GREETING = _same_in_both("Hi there, {{ username }}!", "Hi there, {{ full_name }}!")

_ACCEPTANCE = (
    _GREETING,
    # The general and the mirror template are used for users and organizations alike.
    _user_or_organization_sentence_after(
        "We are happy to share that your application for membership to the AlmaLinux OS Foundation as a member "
        "has been approved."
    ),
    _user_or_organization_sentence_after(
        "We are excited to welcome you as a Mirror sponsor member to the AlmaLinux OS Foundation, and I personally "
        "thank you for supporting our goals and mission. If you ever have any questions about AlmaLinux, or want to "
        "find out more ways you can get involved don't hesitate to ask as we always love a good discussion."
    ),
    # The sponsorship tiers, which only organizations hold.
    _sentence_after(
        "We will send out an invoice for your sponsorship shortly!",
        html=_ORGANIZATION + _PAGE_LINK_HTML,
        text=_ORGANIZATION + _PAGE_LINK_TEXT,
    ),
)

# Only users get this one: organizations have their own renewal template.
_RENEWAL = (
    _sentence_after(
        "We are happy to share that your membership renewal request has been approved! Thank you for your "
        "continued support of the AlmaLinux OS Foundation.",
        html=_USER + _PROFILE_LINK_HTML,
        text=_USER + _PROFILE_LINK_TEXT,
    ),
    _same_in_both(
        "Thanks again, and welcome to the AlmaLinux OS Foundation.",
        "Thanks again for being part of the AlmaLinux OS Foundation.",
    ),
)


def _organization_renewal() -> Reword:
    # The sentence before names the organization already.
    seeded_html = "membership for <strong>{{ organization_name }}</strong> has been renewed!"
    seeded_text = "membership for **{{ organization_name }}** has been renewed!"
    sentence = " {% if membership_start_date %}It runs from " + _TERM + _FIND_IT
    return Reword(
        old_html=seeded_html,
        new_html=f"{seeded_html}{sentence}{_PAGE_LINK_HTML}{{% endif %}}",
        old_text=seeded_text,
        new_text=f"{seeded_text}{sentence}{_PAGE_LINK_TEXT}{{% endif %}}",
    )


_SEEDED_ACCEPTANCE_TEMPLATE_NAMES = tuple(
    f"membership-request-approved-{code}" for code in ("individual", "mirror", "platinum", "gold", "silver", "ruby")
)


def reword(apps: Any, schema_editor: Any) -> None:
    MembershipType = apps.get_model("core", "MembershipType")
    renewal = settings.MEMBERSHIP_REQUEST_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME
    organization_renewal = settings.ORGANIZATION_SPONSORSHIP_RENEWAL_APPROVED_EMAIL_TEMPLATE_NAME
    acceptance = {
        settings.MEMBERSHIP_REQUEST_APPROVED_EMAIL_TEMPLATE_NAME,
        *_SEEDED_ACCEPTANCE_TEMPLATE_NAMES,
        *MembershipType.objects.exclude(acceptance_template__isnull=True).values_list(
            "acceptance_template__name", flat=True
        ),
    }
    reword_seeded_templates(apps, acceptance - {renewal, organization_renewal}, _ACCEPTANCE)
    reword_seeded_templates(apps, [renewal], _RENEWAL)
    reword_seeded_templates(apps, [organization_renewal], [_organization_renewal()])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0153_security_notice_links"),
        ("post_office", "0013_email_recipient_delivery_status_alter_log_status"),
    ]

    operations = [migrations.RunPython(reword, migrations.RunPython.noop)]
