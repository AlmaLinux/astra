from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

# NOTE: This module is imported by migrations. Treat its behavior as effectively
# part of migration history: if you change it, you may change the outcome of a
# fresh install that runs migrations from scratch.


@dataclass(frozen=True, slots=True)
class Reword:
    """One change to a seeded sentence, in the HTML part and in the plain-text part."""

    old_html: str
    new_html: str
    old_text: str = ""
    new_text: str = ""


def reword_seeded_templates(apps: Any, names: Iterable[str], rewords: Iterable[Reword]) -> None:
    """Apply each reword to the named templates that still hold the seeded sentence.

    Templates are edited by operators, so a change is made only where both parts that exist
    still read as seeded: changing one alone could leave the two contradicting each other.
    """
    EmailTemplate = apps.get_model("post_office", "EmailTemplate")
    rewords = tuple(rewords)
    for template in EmailTemplate.objects.filter(name__in=set(names)):
        parts = (template.html_content, template.content)
        for reword in rewords:
            # A replacement may contain what it replaces, so "already there" must be checked too.
            if reword.old_html not in template.html_content or reword.new_html in template.html_content:
                continue
            if template.content and reword.old_text:
                if reword.old_text not in template.content or reword.new_text in template.content:
                    continue
                template.content = template.content.replace(reword.old_text, reword.new_text)
            template.html_content = template.html_content.replace(reword.old_html, reword.new_html)
        if (template.html_content, template.content) != parts:
            template.save(update_fields=["html_content", "content"])
