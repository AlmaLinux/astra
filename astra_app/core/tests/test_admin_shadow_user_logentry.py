
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import RequestFactory, TestCase

from core.freeipa.user import FreeIPAUser
from core.middleware_admin_log import AdminShadowUserLogEntryMiddleware, get_or_create_shadow_user_id


class AdminShadowUserLogEntryTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_shadow_row_loses_rights_the_freeipa_groups_no_longer_give(self):
        get_user_model().objects.create(username="carol", is_staff=True, is_superuser=True, password="x")

        user_id = get_or_create_shadow_user_id("carol", is_staff=True, is_superuser=False)

        row = get_user_model().objects.get(pk=user_id)
        self.assertEqual((row.is_staff, row.is_superuser), (True, False))
        self.assertFalse(row.has_usable_password())

    def test_non_staff_user_requesting_admin_gets_no_shadow_row(self):
        user = FreeIPAUser("mallory", {"uid": ["mallory"], "memberof_group": []})
        self.assertFalse(user.is_staff)

        request = self.factory.get("/admin/")
        request.user = user
        AdminShadowUserLogEntryMiddleware(lambda req: HttpResponse("ok"))(request)

        self.assertFalse(get_user_model().objects.filter(username="mallory").exists())
