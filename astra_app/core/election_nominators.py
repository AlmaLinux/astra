"""Typed nominator identifier helpers.

Legacy nominators are plain FreeIPA usernames.
Organization nominators are encoded as `org:<organization_id>`.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from core.models import Organization
from core.user_helpers import full_names_by_username

ORGANIZATION_NOMINATOR_PREFIX = "org:"


class NominatorKind(StrEnum):
    user = "user"
    organization = "organization"


@dataclass(frozen=True)
class ParsedNominatorIdentifier:
    raw: str
    kind: NominatorKind
    username: str
    organization_id: int | None


def organization_nominator_identifier(*, organization_id: int) -> str:
    return f"{ORGANIZATION_NOMINATOR_PREFIX}{organization_id}"


def parse_nominator_identifier(value: str) -> ParsedNominatorIdentifier:
    raw = str(value or "").strip()
    if not raw:
        return ParsedNominatorIdentifier(
            raw="",
            kind=NominatorKind.user,
            username="",
            organization_id=None,
        )

    if raw.startswith(ORGANIZATION_NOMINATOR_PREFIX):
        organization_id_text = raw.removeprefix(ORGANIZATION_NOMINATOR_PREFIX).strip()
        if organization_id_text.isdigit():
            organization_id = int(organization_id_text)
            if organization_id > 0:
                return ParsedNominatorIdentifier(
                    raw=raw,
                    kind=NominatorKind.organization,
                    username="",
                    organization_id=organization_id,
                )

    return ParsedNominatorIdentifier(
        raw=raw,
        kind=NominatorKind.user,
        username=raw,
        organization_id=None,
    )


def nominator_payloads(nominated_by_values: Iterable[str]) -> dict[str, dict[str, str]]:
    """The API's `{nominated_by, nominator_kind, nominator_name}` for each `nominated_by` value.

    Names come from one FreeIPA lookup and one organization query. A name nobody knows is
    blank, and the UI shows `nominated_by` instead.
    """
    parsed_by_value = {value: parse_nominator_identifier(value) for value in set(nominated_by_values)}
    full_names = full_names_by_username(
        {parsed.username for parsed in parsed_by_value.values() if parsed.username}
    )
    organization_names = dict(
        Organization.objects.filter(
            pk__in={parsed.organization_id for parsed in parsed_by_value.values() if parsed.organization_id is not None}
        ).values_list("id", "name")
    )
    return {
        value: {
            "nominated_by": value,
            "nominator_kind": parsed.kind,
            "nominator_name": (
                organization_names.get(parsed.organization_id, "")
                if parsed.organization_id is not None
                else full_names.get(parsed.username.lower(), "")
            ),
        }
        for value, parsed in parsed_by_value.items()
    }