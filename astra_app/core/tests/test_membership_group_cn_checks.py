from django.conf import settings
from django.core import checks
from django.core.exceptions import ValidationError
from django.test import TestCase

from core.models import FreeIPAPermissionGrant, MembershipType
from core.tests.utils_test_data import ensure_core_categories


class MembershipTypeGroupCNChecksTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

    def test_check_warns_for_enabled_membership_type_without_group_cn(self) -> None:
        MembershipType.objects.update_or_create(
            code="missing_group_cn",
            defaults={
                "name": "Missing Group",
                "group_cn": "",
                "category_id": "individual",
                "sort_order": 999,
                "enabled": True,
            },
        )

        issues = checks.run_checks()

        self.assertTrue(
            any(
                issue.id == "core.W001"
                and issue.obj == "missing_group_cn"
                for issue in issues
            )
        )

    def test_check_warns_for_enabled_membership_type_with_blank_group_cn(self) -> None:
        MembershipType.objects.update_or_create(
            code="missing_group_cn_null",
            defaults={
                "name": "Missing Group Null",
                "group_cn": "",
                "category_id": "individual",
                "sort_order": 998,
                "enabled": True,
            },
        )

        issues = checks.run_checks()

        self.assertTrue(
            any(
                issue.id == "core.W001"
                and issue.obj == "missing_group_cn_null"
                for issue in issues
            )
        )

    def test_check_warns_for_membership_type_using_a_settings_group(self) -> None:
        MembershipType.objects.update_or_create(
            code="bad_group_cn",
            defaults={
                "name": "Bad Group",
                "group_cn": settings.FREEIPA_ADMIN_GROUP,
                "category_id": "individual",
                "sort_order": 997,
                "enabled": True,
            },
        )

        issues = checks.run_checks()

        self.assertTrue(any(issue.id == "core.W003" and issue.obj == "bad_group_cn" for issue in issues))

    def test_full_clean_rejects_settings_and_permission_grant_groups(self) -> None:
        FreeIPAPermissionGrant.objects.create(
            permission="astra.add_membership",
            principal_type=FreeIPAPermissionGrant.PrincipalType.group,
            principal_name="granted",
        )
        for cn in (settings.FREEIPA_ADMIN_GROUP.upper(), settings.FREEIPA_ELECTION_COMMITTEE_GROUP, "granted"):
            with self.subTest(cn=cn):
                membership_type = MembershipType(
                    code="bad_clean", name="Bad", group_cn=cn, category_id="individual", sort_order=1,
                )
                with self.assertRaises(ValidationError) as ctx:
                    membership_type.full_clean()
                self.assertIn("group_cn", ctx.exception.message_dict)
