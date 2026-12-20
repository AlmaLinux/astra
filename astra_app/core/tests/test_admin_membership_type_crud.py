
from unittest.mock import patch

from django.conf import settings
from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse

from core.freeipa.group import FreeIPAGroup
from core.freeipa.user import FreeIPAUser
from core.tests.utils_test_data import ensure_core_categories, login_as_freeipa, patch_freeipa_users


class AdminMembershipTypeCRUDTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        ensure_core_categories()

    def test_admin_can_create_membership_type_and_is_logged(self) -> None:
        from core.models import MembershipType

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        with (
            patch_freeipa_users(admin_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            url = reverse("admin:core_membershiptype_add")
            resp = self.client.post(
                url,
                data={
                    "code": "partner",
                    "name": "Partner",
                    "category": "sponsorship",
                    "sort_order": 70,
                    "enabled": True,
                    "_save": "Save",
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 302)
        self.assertTrue(MembershipType.objects.filter(code="partner").exists())

        ContentType.objects.clear_cache()
        ContentType.objects.get_for_model(MembershipType)

        from django.contrib.auth import get_user_model

        shadow_user = get_user_model().objects.get(username="alice")
        entry = LogEntry.objects.order_by("-action_time").first()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.user_id, shadow_user.pk)
        self.assertEqual(entry.action_flag, ADDITION)
        self.assertEqual(entry.object_id, "partner")

    def test_admin_cannot_edit_code(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.create(
            code="partner",
            name="Partner",
            category_id="sponsorship",
            sort_order=70,
            enabled=True,
        )

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        with (
            patch_freeipa_users(admin_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=[]),
        ):
            url = reverse("admin:core_membershiptype_change", args=["partner"])
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        # When a field is marked readonly_fields, Django admin renders it as a
        # non-input element (no name="code" input).
        self.assertNotContains(resp, 'name="code"')

    def test_admin_can_set_group(self) -> None:
        from core.models import MembershipType

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        groups = [
            FreeIPAGroup("sponsors", {"cn": ["sponsors"], "description": ["Sponsors"]}),
            FreeIPAGroup("mirror-admins", {"cn": ["mirror-admins"], "description": ["Mirror admins"]}),
        ]

        with (
            patch_freeipa_users(admin_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups),
        ):
            url = reverse("admin:core_membershiptype_add")
            resp = self.client.post(
                url,
                data={
                    "code": "partner",
                    "name": "Partner",
                    "group_cn": "mirror-admins",
                    "category": "sponsorship",
                    "sort_order": 70,
                    "enabled": True,
                    "_save": "Save",
                },
                follow=False,
            )

        self.assertEqual(resp.status_code, 302)
        obj = MembershipType.objects.get(code="partner")
        self.assertEqual(obj.group_cn, "mirror-admins")

    def _post_type_with_group(self, group_cn: str, *, grant_group: str | None = None) -> tuple[int, str]:
        """POST the add form; return (status, rendered form errors)."""
        from core.models import FreeIPAPermissionGrant

        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})
        groups = [
            FreeIPAGroup("mirror-admins", {"cn": ["mirror-admins"]}),
            FreeIPAGroup("fas-team", {"cn": ["fas-team"], "objectclass": ["fasgroup"]}),
            FreeIPAGroup("admins", {"cn": ["admins"]}),
            FreeIPAGroup(settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP, {"cn": [settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP]}),
            FreeIPAGroup("granted", {"cn": ["granted"]}),
        ]
        if grant_group:
            FreeIPAPermissionGrant.objects.create(
                permission="astra.add_membership",
                principal_type=FreeIPAPermissionGrant.PrincipalType.group,
                principal_name=grant_group,
            )

        with (
            patch_freeipa_users(admin_user),
            patch("core.freeipa.group.FreeIPAGroup.all", return_value=groups),
        ):
            resp = self.client.post(
                reverse("admin:core_membershiptype_add"),
                data={
                    "code": "partner",
                    "name": "Partner",
                    "group_cn": group_cn,
                    "category": "sponsorship",
                    "sort_order": 70,
                    "enabled": True,
                    "_save": "Save",
                },
            )
        return resp.status_code, resp.content.decode()

    def test_group_cn_rejects_fas_group(self) -> None:
        from core.models import MembershipType

        status, _ = self._post_type_with_group("fas-team")

        self.assertEqual(status, 200)
        self.assertFalse(MembershipType.objects.filter(code="partner").exists())

    def test_group_cn_rejects_missing_group(self) -> None:
        from core.models import MembershipType

        status, _ = self._post_type_with_group("no-such-group")

        self.assertEqual(status, 200)
        self.assertFalse(MembershipType.objects.filter(code="partner").exists())

    def test_group_cn_rejects_settings_groups(self) -> None:
        from core.models import MembershipType

        for cn in ("admins", settings.FREEIPA_MEMBERSHIP_COMMITTEE_GROUP):
            with self.subTest(cn=cn):
                status, _ = self._post_type_with_group(cn)
                self.assertEqual(status, 200)
                self.assertFalse(MembershipType.objects.filter(code="partner").exists())

    def test_group_cn_rejects_permission_grant_group(self) -> None:
        from core.models import MembershipType

        status, _ = self._post_type_with_group("granted", grant_group="granted")

        self.assertEqual(status, 200)
        self.assertFalse(MembershipType.objects.filter(code="partner").exists())

    def test_group_picker_lists_only_usable_groups(self) -> None:
        # An invalid submission re-renders the form with its picker.
        _, body = self._post_type_with_group("no-such-group")

        self.assertIn('<option value="mirror-admins">', body)
        self.assertNotIn('<option value="fas-team">', body)
        self.assertNotIn('<option value="admins">', body)

    def test_changelist_shows_annual_dues_with_thousands_separators(self) -> None:
        from core.models import MembershipType

        MembershipType.objects.update_or_create(
            code="platinum",
            defaults={"name": "Platinum Sponsor", "category_id": "sponsorship", "annual_dues_usd": 100000},
        )
        login_as_freeipa(self.client, "alice")
        admin_user = FreeIPAUser("alice", {"uid": ["alice"], "memberof_group": ["admins"]})

        with patch_freeipa_users(admin_user):
            # Column 3 is the dues column; "-" sorts it descending.
            resp = self.client.get(reverse("admin:core_membershiptype_changelist"), {"o": "-3"})

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "$100,000")
        # Sorting by the dues column orders by the stored number: the default
        # sort_order would list individual (10) before platinum (30).
        row_codes = [obj.code for obj in resp.context["cl"].result_list]
        self.assertLess(row_codes.index("platinum"), row_codes.index("individual"))
