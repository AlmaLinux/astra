from __future__ import annotations

from django.conf import settings
from django.db import migrations

from core.permissions import ASTRA_ADD_ELECTION


_MEMBERSHIP_TYPE_GROUP_CNS: dict[str, str] = {
    "individual": "individual-members",
    "mirror": "mirror-members",
    "silver": "silver-sponsors",
    "ruby": "ruby-sponsors",
    "gold": "gold-sponsors",
    "platinum": "platinum-sponsors",
}


def _seed_membership_type_group_cns(apps, schema_editor) -> None:
    MembershipType = apps.get_model("core", "MembershipType")

    for membership_type_code, group_cn in _MEMBERSHIP_TYPE_GROUP_CNS.items():
        MembershipType.objects.filter(code=membership_type_code).update(group_cn=group_cn)


def _seed_election_committee_permission(apps, schema_editor) -> None:
    FreeIPAPermissionGrant = apps.get_model("core", "FreeIPAPermissionGrant")

    FreeIPAPermissionGrant.objects.get_or_create(
        permission=ASTRA_ADD_ELECTION,
        principal_type="group",
        principal_name=settings.FREEIPA_ELECTION_COMMITTEE_GROUP,
    )


class Migration(migrations.Migration):
    # The FreeIPA groups these rows point at are created by the startup sync (core.startup),
    # not here: migrations must not write to FreeIPA.
    dependencies = [
        ("core", "0050_reset_agreements_to_almalinux_coc"),
    ]

    operations = [
        migrations.RunPython(_seed_membership_type_group_cns, migrations.RunPython.noop),
        migrations.RunPython(_seed_election_committee_permission, migrations.RunPython.noop),
    ]
