from django.test import RequestFactory, SimpleTestCase

from core.views_utils import DataTablesOrder, parse_datatables_request_base


def _datatables_query(**overrides: str) -> dict[str, str]:
    return {
        "draw": "2",
        "start": "0",
        "length": "25",
        "search[value]": "",
        "search[regex]": "false",
        "order[0][column]": "0",
        "order[0][dir]": "asc",
        "order[0][name]": "requested_at",
        "columns[0][data]": "request_id",
        "columns[0][name]": "requested_at",
        "columns[0][searchable]": "true",
        "columns[0][orderable]": "true",
        "columns[0][search][value]": "",
        "columns[0][search][regex]": "false",
        **overrides,
    }


class ParseDatatablesRequestBaseTests(SimpleTestCase):
    def test_parses_the_standard_params(self) -> None:
        request = RequestFactory().get("/api/", _datatables_query())

        self.assertEqual(parse_datatables_request_base(request, allow_cache_buster=False), (2, 0, 25))

    def test_rejects_params_unless_additionally_allowed(self) -> None:
        request = RequestFactory().get("/api/", _datatables_query(q="alice"))

        with self.assertRaisesMessage(ValueError, "Invalid query parameters."):
            parse_datatables_request_base(request, allow_cache_buster=False)
        self.assertEqual(
            parse_datatables_request_base(request, allow_cache_buster=False, additional_allowed_params={"q"}),
            (2, 0, 25),
        )

    def test_rejects_non_digit_cache_buster_when_enabled(self) -> None:
        request = RequestFactory().get("/api/", _datatables_query(_="not-a-number"))

        with self.assertRaisesMessage(ValueError, "Invalid query parameters."):
            parse_datatables_request_base(request, allow_cache_buster=True)

    def test_rejects_invalid_search_regex_flag(self) -> None:
        request = RequestFactory().get("/api/", _datatables_query(**{"search[regex]": "true"}))

        with self.assertRaisesMessage(ValueError, "Invalid query parameters."):
            parse_datatables_request_base(request, allow_cache_buster=False)

    def test_expected_order_must_match_column_direction_and_flags(self) -> None:
        order = DataTablesOrder(data="request_id", direction="asc")
        mismatches = [
            {"order[0][column]": "1"},
            {"order[0][dir]": "desc"},
            {"columns[0][data]": "other"},
            {"columns[0][searchable]": "false"},
            {"columns[0][orderable]": "false"},
        ]
        for overrides in mismatches:
            with self.subTest(overrides=overrides):
                request = RequestFactory().get("/api/", _datatables_query(**overrides))
                with self.assertRaisesMessage(ValueError, "Invalid query parameters."):
                    parse_datatables_request_base(request, allow_cache_buster=False, expected_order=order)

        request = RequestFactory().get("/api/", _datatables_query(**{"order[0][name]": "anything"}))
        self.assertEqual(
            parse_datatables_request_base(request, allow_cache_buster=False, expected_order=order),
            (2, 0, 25),
        )

    def test_named_expected_order_also_checks_both_names(self) -> None:
        order = DataTablesOrder(data="request_id", direction="asc", name="requested_at")
        for overrides in ({"order[0][name]": "other"}, {"columns[0][name]": "other"}):
            with self.subTest(overrides=overrides):
                request = RequestFactory().get("/api/", _datatables_query(**overrides))
                with self.assertRaisesMessage(ValueError, "Invalid query parameters."):
                    parse_datatables_request_base(request, allow_cache_buster=False, expected_order=order)

        request = RequestFactory().get("/api/", _datatables_query())
        self.assertEqual(
            parse_datatables_request_base(request, allow_cache_buster=False, expected_order=order),
            (2, 0, 25),
        )
