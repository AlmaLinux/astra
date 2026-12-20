
from unittest.mock import patch

from django.test import TestCase

from core.freeipa.group import FreeIPAGroup
from core.tests.utils_test_data import login_as_freeipa, make_freeipa_user, patch_freeipa_users


class GroupDetailInfoRowsHiddenTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch_freeipa_users(make_freeipa_user("admin")))
        login_as_freeipa(self.client, "admin")

    def test_group_detail_hides_empty_info_rows(self) -> None:
        group = FreeIPAGroup(
            "parent",
            {
                "cn": ["parent"],
                "description": [""],
                "member_user": [],
                "member_group": [],
                "membermanager_user": [],
                "membermanager_group": [],
                "objectclass": ["fasgroup"],
            },
        )

        with patch("core.freeipa.group.FreeIPAGroup.get", return_value=group):
            resp = self.client.get("/group/parent/")

        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Mailing list")
        self.assertNotContains(resp, "IRC channels")
        self.assertNotContains(resp, "Discussion URL")
        self.assertNotContains(resp, "URL")
