import json
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.middleware import ApiJsonErrorMiddleware
from core.tests.utils_test_data import login_as_freeipa


class ApiJsonErrorMiddlewareTests(TestCase):
    """API views may raise Http404/PermissionDenied; the Vue must still get a JSON body it can read."""

    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})
        patcher = patch("core.freeipa.user.FreeIPAUser.get", return_value=alice)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_http404_raised_in_api_view_is_a_json_404(self) -> None:
        response = self.client.get(reverse("api-election-detail-page", args=[987654]))

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"ok": False, "error": "Not found."})
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    def test_permission_denied_raised_in_api_view_is_a_json_403_with_its_reason(self) -> None:
        middleware = ApiJsonErrorMiddleware(lambda request: HttpResponse())
        request = RequestFactory().get("/api/v1/anything")

        reasoned = middleware.process_exception(request, PermissionDenied("Sign the CoC first."))
        bare = middleware.process_exception(request, PermissionDenied())

        self.assertEqual((reasoned.status_code, json.loads(reasoned.content)), (403, {"ok": False, "error": "Sign the CoC first."}))
        self.assertEqual(json.loads(bare.content), {"ok": False, "error": "Permission denied."})

    def test_http404_raised_in_page_view_keeps_the_html_404(self) -> None:
        response = self.client.get(reverse("election-detail", args=[987654]))

        self.assertEqual(response.status_code, 404)
        self.assertNotEqual(response["Content-Type"], "application/json")
