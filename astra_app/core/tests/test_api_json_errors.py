import json

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from core.freeipa.user import FreeIPAUser
from core.middleware import ApiJsonErrorMiddleware
from core.tests.utils_test_data import login_as_freeipa, patch_freeipa_users


class ApiJsonErrorMiddlewareTests(TestCase):
    """API views may raise Http404/PermissionDenied; the Vue must still get a JSON body it can read."""

    def setUp(self) -> None:
        super().setUp()
        login_as_freeipa(self.client, "alice")
        alice = FreeIPAUser("alice", {"uid": ["alice"], "mail": ["alice@example.com"], "memberof_group": []})
        patcher = patch_freeipa_users(alice)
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

    def test_an_unknown_api_url_is_a_json_404(self) -> None:
        response = self.client.get("/api/v1/no-such-endpoint")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"ok": False, "error": "Not found."})

    def test_an_unknown_page_url_keeps_the_html_404(self) -> None:
        response = self.client.get("/no-such-page/")

        self.assertEqual(response.status_code, 404)
        self.assertNotEqual(response["Content-Type"], "application/json")

    def test_a_csrf_rejection_under_api_is_a_json_403(self) -> None:
        client = Client(enforce_csrf_checks=True)

        response = client.post("/api/v1/auth/password-reset", data={})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"ok": False, "error": "CSRF verification failed."})

    def test_a_csrf_rejection_on_a_page_keeps_the_html_403(self) -> None:
        response = Client(enforce_csrf_checks=True).post("/login/", data={})

        self.assertEqual(response.status_code, 403)
        self.assertNotEqual(response["Content-Type"], "application/json")

    def test_http404_raised_in_page_view_keeps_the_html_404(self) -> None:
        response = self.client.get(reverse("election-detail", args=[987654]))

        self.assertEqual(response.status_code, 404)
        self.assertNotEqual(response["Content-Type"], "application/json")
