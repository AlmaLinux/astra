
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import RequestFactory, TestCase

from core.freeipa.user import FreeIPAUser
from core.middleware_admin_log import AdminShadowUserLogEntryMiddleware


class AdminShadowUserLogEntryTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_non_staff_user_requesting_admin_gets_no_shadow_row(self):
        user = FreeIPAUser("mallory", {"uid": ["mallory"], "memberof_group": []})
        self.assertFalse(user.is_staff)

        request = self.factory.get("/admin/")
        request.user = user
        AdminShadowUserLogEntryMiddleware(lambda req: HttpResponse("ok"))(request)

        self.assertFalse(get_user_model().objects.filter(username="mallory").exists())
