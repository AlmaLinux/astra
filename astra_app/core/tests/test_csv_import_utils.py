import csv
import datetime
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from tablib import Dataset

from core.csv_import_utils import (
    attach_unmatched_csv_to_result,
    get_result_attr,
    get_result_row_errors,
    get_result_totals,
    normalize_csv_name,
    parse_csv_date,
    resolve_column_header,
    sanitize_csv_cell,
)

_SANITIZE_CASES = json.loads((Path(__file__).parent / "data" / "csv_cell_sanitization.json").read_text())["cases"]


class ParseCsvDateTests(TestCase):
    def test_dates_that_can_be_read_only_one_way_are_accepted(self) -> None:
        cases = [
            ("2022-07-12", datetime.date(2022, 7, 12)),
            ("2022/07/12", datetime.date(2022, 7, 12)),
            ("2022.7.2", datetime.date(2022, 7, 2)),
            ("20220712", datetime.date(2022, 7, 12)),
            ("25/12/2026", datetime.date(2026, 12, 25)),
            ("12/25/2026", datetime.date(2026, 12, 25)),
            ("25.12.2026", datetime.date(2026, 12, 25)),
            ("12/25/26", datetime.date(2026, 12, 25)),
            ("03/03/2026", datetime.date(2026, 3, 3)),
            ("Nov 1, 2026", datetime.date(2026, 11, 1)),
            ("november 1st 2026", datetime.date(2026, 11, 1)),
            ("Sept. 3, 2026", datetime.date(2026, 9, 3)),
            ("1 November 2026", datetime.date(2026, 11, 1)),
            ("1-Nov-26", datetime.date(2026, 11, 1)),
            ("2026-Nov-01", datetime.date(2026, 11, 1)),
            # A time or a zone behind the date, as exports write it.
            ("2026-11-01 00:00:00", datetime.date(2026, 11, 1)),
            ("2026-11-01T23:30:00+02:00", datetime.date(2026, 11, 1)),
            ("2022-07-12T05:52:20.123456Z", datetime.date(2022, 7, 12)),
            ("2026-11-01 00:00 UTC", datetime.date(2026, 11, 1)),
            ("11/21/2023 19:41:09", datetime.date(2023, 11, 21)),
            ("25/12/2026 9:30 PM", datetime.date(2026, 12, 25)),
        ]

        for raw_value, expected in cases:
            with self.subTest(raw_value=raw_value):
                self.assertEqual(parse_csv_date(raw_value), expected)

    def test_an_empty_value_is_no_date(self) -> None:
        for raw_value in ("", "   ", None):
            with self.subTest(raw_value=raw_value):
                self.assertIsNone(parse_csv_date(raw_value))

    def test_a_date_with_two_readings_is_refused_with_both(self) -> None:
        cases = [
            ("01/11/2026", "Jan 11 or Nov 1? Write the date as 2026-11-01."),
            ("7/12/2022 5:52:20", "Jul 12 or Dec 7? Write the date as 2022-12-07."),
            ("01-11-26", "Jan 11 or Nov 1? Write the date as 2026-11-01."),
            # A two-digit year may also come first.
            ("25/12/26", "Dec 25, 2026 or Dec 26, 2025? Write the date as 2025-12-26."),
        ]

        for raw_value, message in cases:
            with self.subTest(raw_value=raw_value):
                with self.assertRaises(ValueError) as raised:
                    parse_csv_date(raw_value)
                self.assertEqual(str(raised.exception), message)

    def test_what_is_not_a_whole_date_is_refused(self) -> None:
        # Fragments too: nothing is filled in from today.
        for raw_value in (
            "31/31/2026",
            "2026-02-30",
            "13/13/2026",
            "12",
            "Jan",
            "2026",
            "10:30",
            "Nov 2026",
            "1 Nov",
            "01/11-2026",
            "123/1/2026",
            "soon",
            "2026-11-01 or later",
        ):
            with self.subTest(raw_value=raw_value):
                with self.assertRaises(ValueError) as raised:
                    parse_csv_date(raw_value)
                self.assertEqual(str(raised.exception), "This isn't a date.")


class SanitizeCsvCellTests(TestCase):
    def test_shared_fixtures(self) -> None:
        # Same fixtures as frontend/src/shared/__tests__/csv.test.ts: the browser and server rules must agree.
        for case in _SANITIZE_CASES:
            with self.subTest(case["name"]):
                self.assertEqual(sanitize_csv_cell(case["input"]), case["expected"])


class NormalizeCsvNameTests(TestCase):
    def test_normalize_csv_name_is_case_insensitive(self) -> None:
        self.assertEqual(normalize_csv_name("Alice Example"), normalize_csv_name("aLiCe eXample"))

    def test_normalize_csv_name_uses_unicode_casefold(self) -> None:
        self.assertEqual(normalize_csv_name("Straße"), normalize_csv_name("STRASSE"))


class ResolveColumnHeaderTests(TestCase):
    def test_resolve_column_header_uses_exact_override_first(self) -> None:
        headers = ["Email", "Name"]
        header_by_norm = {"email": "Email", "name": "Name"}

        resolved = resolve_column_header(
            "email",
            headers,
            header_by_norm,
            {"email": "Email"},
            "email",
        )

        self.assertEqual(resolved, "Email")

    def test_resolve_column_header_uses_normalized_override(self) -> None:
        headers = ["E-mail Address", "Name"]
        header_by_norm = {"emailaddress": "E-mail Address", "name": "Name"}

        resolved = resolve_column_header(
            "email",
            headers,
            header_by_norm,
            {"email": "email address"},
            "email",
            "emailaddress",
        )

        self.assertEqual(resolved, "E-mail Address")

    def test_resolve_column_header_raises_on_unknown_override(self) -> None:
        with self.assertRaisesRegex(ValueError, "Column 'unknown' not found"):
            resolve_column_header(
                "email",
                ["Email"],
                {"email": "Email"},
                {"email": "unknown"},
                "email",
            )

    def test_resolve_column_header_uses_fallback_norms(self) -> None:
        resolved = resolve_column_header(
            "membership_end_date",
            ["Expiry Date"],
            {"expirydate": "Expiry Date"},
            {},
            "membershipenddate",
            "expirydate",
        )

        self.assertEqual(resolved, "Expiry Date")

    def test_resolve_column_header_returns_none_when_no_match(self) -> None:
        resolved = resolve_column_header(
            "membership_end_date",
            ["Email", "Name"],
            {"email": "Email", "name": "Name"},
            {},
            "membershipenddate",
            "expirydate",
        )

        self.assertIsNone(resolved)


class AttachUnmatchedCsvToResultTests(TestCase):
    def test_attach_unmatched_csv_to_result_sets_result_attrs(self) -> None:
        result = SimpleNamespace()
        dataset = Dataset()
        dataset.headers = ["Email", "reason"]
        dataset.append(["missing@example.org", "No match"])

        with (
            patch("core.csv_import_utils.secrets.token_urlsafe", return_value="token-123"),
            patch("core.csv_import_utils.reverse", return_value="/admin/download/token-123/") as reverse,
        ):
            attach_unmatched_csv_to_result(
                result=result,
                dataset=dataset,
                reverse_url_name="admin:core_membershipcsvimportlink_download_unmatched",
            )

        self.assertIn("missing@example.org", result.unmatched_csv_content)
        self.assertEqual(result.unmatched_download_url, "/admin/download/token-123/")
        reverse.assert_called_once_with(
            "admin:core_membershipcsvimportlink_download_unmatched",
            kwargs={"token": "token-123"},
        )

    def test_attach_unmatched_csv_to_result_neutralises_formulas_in_headers_and_cells(self) -> None:
        result = SimpleNamespace()
        dataset = Dataset()
        dataset.headers = ["=HYPERLINK(1)", "Email"]
        dataset.append(["+cmd", "@evil"])

        with patch("core.csv_import_utils.reverse", return_value="/x/"):
            attach_unmatched_csv_to_result(
                result=result,
                dataset=dataset,
                reverse_url_name="admin:core_membershipcsvimportlink_download_unmatched",
            )

        self.assertEqual(
            list(csv.reader(io.StringIO(result.unmatched_csv_content))),
            [["'=HYPERLINK(1)", "Email"], ["'+cmd", "'@evil"]],
        )


class ImportResultAccessHelpersTests(TestCase):
    def test_get_result_totals_tolerates_missing_or_invalid_totals_attr(self) -> None:
        class BrokenTotalsResult:
            @property
            def totals(self) -> object:
                raise TypeError("broken totals")

        self.assertEqual(get_result_totals(SimpleNamespace()), {})
        self.assertEqual(get_result_totals(BrokenTotalsResult()), {})
        self.assertEqual(get_result_totals(SimpleNamespace(totals={"error": 2})), {"error": 2})
        self.assertEqual(get_result_totals(SimpleNamespace(totals=5)), {})

        # Reporting a finished import must not fail on row errors of an unexpected shape.
        for row_errors in (5, lambda: 5, lambda required: []):
            self.assertEqual(get_result_row_errors(SimpleNamespace(row_errors=row_errors)), [])

    def test_get_result_row_errors_supports_tuple_and_flat_shapes(self) -> None:
        pair_error = SimpleNamespace(error=ValueError("bad row"), traceback="traceback")
        flat_error = SimpleNamespace(error=ValueError("other row"), traceback="traceback", number=4)

        pair_result = SimpleNamespace(row_errors=lambda: [(3, [pair_error])])
        flat_result = SimpleNamespace(row_errors=lambda: [flat_error])

        self.assertEqual(get_result_row_errors(pair_result), [(3, pair_error)])
        self.assertEqual(get_result_row_errors(flat_result), [(4, flat_error)])

    def test_get_result_attr_returns_default_when_optional_attr_is_missing(self) -> None:
        class BrokenAttrResult:
            @property
            def unmatched_download_url(self) -> str:
                raise AttributeError("missing")

        self.assertEqual(get_result_attr(SimpleNamespace(), "unmatched_download_url", ""), "")
        self.assertEqual(get_result_attr(BrokenAttrResult(), "unmatched_download_url", ""), "")
        self.assertEqual(
            get_result_attr(SimpleNamespace(unmatched_download_url="/download/token/"), "unmatched_download_url", ""),
            "/download/token/",
        )
