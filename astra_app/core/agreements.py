import re
from collections.abc import Iterable
from dataclasses import dataclass

from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe
from markdownify.templatetags.markdownify import markdownify

from core.freeipa.agreement import FreeIPAFASAgreement
from core.freeipa.group import FreeIPAGroup


def render_agreement_markdown(description: str) -> SafeString:
    """Render a FreeIPA-writable agreement description as sanitised HTML.

    Escaping first keeps raw HTML from FreeIPA admins (who need not be Astra
    admins) inert; bleach then restricts what Markdown itself can emit.
    """
    # The page showing a description has its own main heading, so the description's top ones go a level down.
    # `markdownify` output is bleached, so only real tags match, and they stay safe.
    return mark_safe(re.sub(r"<(/?)h1\b", r"<\1h2", markdownify(escape(description))))


@dataclass(frozen=True, slots=True)
class AgreementForUser:
    cn: str
    description: str
    signed: bool
    applicable: bool
    enabled: bool
    groups: tuple[str, ...]


def has_enabled_agreements() -> bool:
    for agreement in FreeIPAFASAgreement.all():
        if agreement.enabled:
            return True
    return False


def list_agreements_for_user(
    username: str,
    *,
    user_groups: Iterable[str],
    include_disabled: bool = False,
    applicable_only: bool = False,
) -> list[AgreementForUser]:
    username = username.strip().lower()
    groups_set = {g.lower() for g in user_groups}

    out: list[AgreementForUser] = []
    for agreement in FreeIPAFASAgreement.all():
        cn = agreement.cn
        if not cn:
            continue

        enabled = bool(agreement.enabled)

        if not include_disabled and not enabled:
            continue

        groups_source = list(agreement.groups)

        agreement_groups = {str(group).lower() for group in groups_source}
        applicable = not agreement_groups or bool(groups_set & agreement_groups)
        if applicable_only and not applicable:
            continue

        groups = tuple(sorted(groups_source, key=str.lower))

        description = str(agreement.description)

        out.append(
            AgreementForUser(
                cn=cn,
                description=description,
                signed=username in agreement.users,
                applicable=applicable,
                enabled=enabled,
                groups=groups,
            )
        )

    return sorted(out, key=lambda a: a.cn.lower())


def fas_group_cns() -> set[str]:
    """CNs of the FAS groups: the only groups Astra shows a page for."""
    return {group.cn for group in FreeIPAGroup.all() if group.fas_group}


def missing_group_agreements(
    agreements: Iterable[AgreementForUser], *, user_groups: Iterable[str]
) -> dict[str, set[str]]:
    """The unsigned agreements that a FAS group among *user_groups* needs: CN -> those groups.

    Takes the listed agreements, as asking per group would re-read them for every group.
    """
    groups = set(user_groups)
    needed: dict[str, set[str]] = {}
    for agreement in agreements:
        gated_groups = {group.lower() for group in agreement.groups}
        if not agreement.signed and (required_by := {cn for cn in groups if cn.lower() in gated_groups}):
            needed[agreement.cn] = required_by
    if not needed:
        return {}
    fas_cns = fas_group_cns()
    return {cn: required_by for cn, groups in needed.items() if (required_by := groups & fas_cns)}


def get_agreement_for_user(
    username: str,
    agreement_cn: str,
    *,
    user_groups: Iterable[str] = (),
    include_disabled: bool = False,
) -> AgreementForUser | None:
    agreement_key = agreement_cn.strip().lower()
    if not agreement_key:
        return None

    for agreement in list_agreements_for_user(
        username,
        user_groups=user_groups,
        include_disabled=include_disabled,
        applicable_only=False,
    ):
        if agreement.cn.lower() == agreement_key:
            return agreement

    return None


def _gating_agreements(group_cns: tuple[str, ...]) -> list[FreeIPAFASAgreement]:
    """The enabled agreements that list any of *group_cns* among their groups, ordered by CN."""
    group_keys = {cn.strip().lower() for cn in group_cns} - {""}
    if not group_keys:
        return []
    return sorted(
        (
            agreement
            for agreement in FreeIPAFASAgreement.all()
            if agreement.cn and agreement.enabled and group_keys & {group.lower() for group in agreement.groups}
        ),
        key=lambda agreement: agreement.cn.lower(),
    )


def required_agreements_for_group(*group_cns: str) -> list[str]:
    """CNs of the agreements a user must sign before joining the group(s) *group_cns*.

    Pass a group's `lineage` to include the agreements of the groups it is nested in: members
    of a nested group are indirect members of its parents, and FreeIPA does not enforce
    agreements for indirect members.
    """
    return [agreement.cn for agreement in _gating_agreements(group_cns)]


def missing_required_agreements_for_user_in_group(username: str, *group_cns: str) -> list[str]:
    """CNs of the agreements *username* must still sign before joining the group(s) *group_cns*."""
    username = username.strip().lower()
    if not username:
        return []
    return [agreement.cn for agreement in _gating_agreements(group_cns) if username not in agreement.users]
