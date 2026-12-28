from typing import Any, cast

from django.test import TestCase

from core.models import MembershipLog, MembershipType, MembershipTypeCategory, Organization
from core.tests.utils_test_data import FAR_FUTURE


class MembershipTargetIdentitySSOTTests(TestCase):
    def setUp(self) -> None:
        MembershipTypeCategory.objects.update_or_create(
            name="sponsorship",
            defaults={"is_individual": False, "is_organization": True},
        )
        MembershipType.objects.update_or_create(
            code="gold",
            defaults={
                "name": "Gold",
                "category_id": "sponsorship",
                "sort_order": 2,
                "enabled": True,
                "group_cn": "sponsor-group",
            },
        )

    def test_membershiplog_queryset_org_matching_covers_live_and_deleted_organization(self) -> None:
        membership_type = MembershipType.objects.get(code="gold")
        primary_org = Organization.objects.create(name="Primary", representative="rep")
        secondary_org = Organization.objects.create(name="Secondary", representative="rep2")

        fk_match = MembershipLog.objects.create(
            actor_username="reviewer",
            action=MembershipLog.Action.approved,
            expires_at=FAR_FUTURE,
            membership_type=membership_type,
            target_organization=primary_org,
        )
        deleted_match = MembershipLog.objects.create(
            actor_username="reviewer",
            action=MembershipLog.Action.terminated,
            membership_type=membership_type,
            deleted_organization_id=primary_org.pk,
            deleted_organization_name="Primary snapshot",
        )
        MembershipLog.objects.create(
            actor_username="reviewer",
            action=MembershipLog.Action.approved,
            expires_at=FAR_FUTURE,
            membership_type=membership_type,
            target_organization=secondary_org,
        )

        logs_manager = cast(Any, MembershipLog.objects)
        matched_ids = set(
            logs_manager.for_organization(primary_org.pk).values_list("pk", flat=True)
        )
        self.assertEqual(matched_ids, {fk_match.pk, deleted_match.pk})
