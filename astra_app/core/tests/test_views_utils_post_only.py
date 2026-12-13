import json

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from core.views_utils import json_get_only, json_methods_only, request_data, url_template


class RequestDataTests(SimpleTestCase):
    def test_reads_form_and_json_object_bodies(self) -> None:
        form_request = RequestFactory().post("/", {"confirm": "yes"})
        json_request = RequestFactory().post("/", data=json.dumps({"confirm": "yes"}), content_type="application/json")

        self.assertEqual(request_data(form_request).get("confirm"), "yes")
        self.assertEqual(request_data(json_request).get("confirm"), "yes")

    def test_json_body_that_is_not_an_object_reads_as_empty(self) -> None:
        for body in ("[1, 2]", '"text"', "null", "{not json", b"\xff\xfe\x00"):
            with self.subTest(body=body):
                request = RequestFactory().post("/", data=body, content_type="application/json")
                self.assertEqual(request_data(request), {})


class JsonMethodsOnlyTests(SimpleTestCase):
    def test_other_methods_get_a_json_405_naming_the_allowed_ones(self) -> None:
        @json_get_only
        def _get_view(_request):
            return HttpResponse("ok")

        @json_methods_only("GET", "PUT")
        def _get_put_view(_request):
            return HttpResponse("ok")

        response = _get_view(RequestFactory().post("/"))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(json.loads(response.content), {"ok": False, "error": "Method not allowed."})
        self.assertEqual(response["Allow"], "GET")
        self.assertEqual(_get_view(RequestFactory().get("/")).status_code, 200)

        self.assertEqual(_get_put_view(RequestFactory().delete("/"))["Allow"], "GET, PUT")
        self.assertEqual(_get_put_view(RequestFactory().put("/")).status_code, 200)


class UrlTemplateTests(SimpleTestCase):
    def test_placeholders_fill_int_and_str_parameters_and_fixed_values_stay(self) -> None:
        self.assertEqual(url_template("membership-request-detail", pk="request_id"), "/membership/request/__request_id__/")
        self.assertEqual(url_template("user-profile", username="username"), "/user/__username__/")
        self.assertEqual(
            url_template(
                "api-organization-sponsorship-invoice-regenerate",
                fixed={"organization_id": 7},
                membership_type_code="membership_type_code",
            ),
            "/api/v1/organizations/7/sponsorship/__membership_type_code__/invoice/regenerate",
        )
