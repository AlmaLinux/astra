from django.test import RequestFactory, SimpleTestCase

from core.views_utils import parse_page_request


class ParsePageRequestTests(SimpleTestCase):
    def test_parses_page_and_page_size(self) -> None:
        request = RequestFactory().get("/api/", {"page": "3", "page_size": "25"})

        self.assertEqual(parse_page_request(request), ("3", 25))

    def test_page_defaults_to_the_first(self) -> None:
        request = RequestFactory().get("/api/", {"page_size": "25"})

        self.assertEqual(parse_page_request(request), ("1", 25))

    def test_rejects_params_unless_additionally_allowed(self) -> None:
        request = RequestFactory().get("/api/", {"page_size": "25", "q": "alice"})

        with self.assertRaisesMessage(ValueError, "Invalid query parameters."):
            parse_page_request(request)
        self.assertEqual(parse_page_request(request, additional_allowed_params={"q"}), ("1", 25))

    def test_rejects_invalid_values(self) -> None:
        invalid = [
            {},
            {"page_size": "0"},
            {"page_size": "101"},
            {"page_size": "ten"},
            {"page_size": "25", "page": "0"},
            {"page_size": "25", "page": "-1"},
            {"page_size": "25", "page": "last"},
            {"page_size": "25", "start": "0"},
        ]
        for query in invalid:
            with self.subTest(query=query):
                request = RequestFactory().get("/api/", query)
                with self.assertRaisesMessage(ValueError, "Invalid query parameters."):
                    parse_page_request(request)
