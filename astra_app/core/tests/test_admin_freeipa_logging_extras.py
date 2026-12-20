from __future__ import annotations

from unittest.mock import Mock, patch

from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory, TestCase
from django.urls import reverse

from core.admin._base import FreeIPAModelAdmin
from core.models import IPAUser


class _DummyAdmin(FreeIPAModelAdmin):
    pass


class AdminFreeIPALoggingExtrasTests(TestCase):
    def test_changeform_view_unhandled_exception_logs_exception_fields(self) -> None:
        admin_site = AdminSite()
        model_admin = _DummyAdmin(IPAUser, admin_site)
        model_admin.message_user = Mock()

        request = RequestFactory().get("/admin/core/ipauser/alice/change/")

        with (
            patch(
                "django.contrib.admin.options.ModelAdmin.changeform_view",
                side_effect=Exception("kaboom"),
            ),
            patch("core.admin._base.logger") as logger,
        ):
            resp = model_admin.changeform_view(request, object_id="alice")

        self.assertEqual(resp.status_code, 302)
        self.assertTrue(logger.exception.called)
        _args, kwargs = logger.exception.call_args
        self.assertIn("extra", kwargs)
        self.assertEqual(
            kwargs["extra"],
            {
                "error_type": "Exception",
                "error_message": "kaboom",
                "error_repr": "Exception('kaboom')",
                "error_args": "('kaboom',)",
            },
        )

    def test_failed_get_redirects_to_changelist_but_failed_post_stays_on_the_page(self) -> None:
        model_admin = _DummyAdmin(IPAUser, AdminSite())
        model_admin.message_user = Mock()
        change_url = "/admin/core/ipauser/alice/change/"

        with (
            patch("django.contrib.admin.options.ModelAdmin.changeform_view", side_effect=Exception("kaboom")),
            patch("core.admin._base.logger"),
        ):
            get_resp = model_admin.changeform_view(RequestFactory().get(change_url), object_id="alice")
            post_resp = model_admin.changeform_view(RequestFactory().post(change_url), object_id="alice")

        # Redirecting a failed GET back to itself would loop until the browser gives up.
        self.assertEqual(get_resp.url, reverse("admin:core_ipauser_changelist"))
        self.assertEqual(post_resp.url, change_url)
