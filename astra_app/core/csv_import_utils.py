import csv
import datetime
import io
import itertools
import logging
import re
import secrets
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, override

from dateutil import parser as dateutil_parser
from django import forms
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.urls import reverse
from import_export.formats import base_formats
from import_export.forms import ConfirmImportForm, ImportForm
from tablib import Dataset

from core.forms_membership import MembershipRequestForm
from core.logging_extras import current_exception_log_fields
from core.models import MembershipType, Organization
from core.text import format_calendar_date, normalize_str

logger = logging.getLogger(__name__)

AUTO_DETECT_CHOICE: tuple[str, str] = ("", "Auto-detect")

_CSV_SNIFF_CHARS = 64 * 1024


def build_csv_header_choices(headers: Sequence[str]) -> list[tuple[str, str]]:
    return [AUTO_DETECT_CHOICE, *[(header, header) for header in headers]]


def get_result_attr[T](result: Any, attr_name: str, default: T) -> Any | T:
    # import-export Result objects are duck-typed and some optional attributes
    # are missing or raise during access depending on the execution path.
    try:
        value = getattr(result, attr_name)
    except Exception:  # noqa: BLE001  duck-typed result attributes may raise anything; the default is the contract
        return default
    return default if value is None else value


def get_result_totals(result: Any) -> dict[str, Any]:
    totals = get_result_attr(result, "totals", {})
    try:
        return dict(totals or {})
    except (TypeError, ValueError):
        return {}


def _coerce_result_sequence(value: Any) -> list[Any]:
    if callable(value):
        try:
            value = value()
        except TypeError:
            return []

    try:
        return list(value or [])
    except TypeError:
        return []


def get_result_row_errors(result: Any) -> list[tuple[int | None, Any]]:
    """Each row error with its row number.

    import-export 4.3.x returns list[tuple[int, list[Error]]] from Result.row_errors(), while
    other versions expose Error objects directly; both shapes are flattened here.
    """
    raw = _coerce_result_sequence(get_result_attr(result, "row_errors", None))
    try:
        return [(int(row_number), error) for row_number, errors in raw for error in errors or []]
    except (TypeError, ValueError):
        # Error objects carry their own row number, when they have one.
        return [(getattr(error, "number", None), error) for error in raw]


def set_form_column_field_choices(
    *,
    form: forms.Form,
    field_names: Sequence[str],
    headers: Sequence[str],
) -> None:
    choices = build_csv_header_choices(headers)
    for field_name in field_names:
        if field_name in form.fields:
            form.fields[field_name].choices = choices


def norm_csv_header(value: str) -> str:
    return "".join(ch for ch in value.strip().lower() if ch.isalnum())


# Header aliases for the membership-term columns both membership importers read.
TERM_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "membership_start_date": ("membershipstartdate", "startdate"),
    "membership_end_date": (
        "membershipenddate",
        "enddate",
        "membershipexpirydate",
        "membershipexpirationdate",
        "expirydate",
        "expirationdate",
    ),
}


def resolve_column_header(
    field_name: str,
    headers: Sequence[str],
    header_by_norm: Mapping[str, str],
    column_overrides: Mapping[str, str],
    *fallback_norms: str,
) -> str | None:
    override = normalize_str(column_overrides.get(field_name, ""))
    if override:
        if override in headers:
            return override

        override_norm = norm_csv_header(override)
        resolved_override = header_by_norm.get(override_norm)
        if resolved_override:
            return resolved_override

        raise ValueError(f"Column '{override}' not found in CSV headers")

    for fallback in fallback_norms:
        fallback_norm = norm_csv_header(fallback)
        resolved = header_by_norm.get(fallback_norm)
        if resolved:
            return resolved
    return None


def attach_unmatched_csv_to_result(
    result: Any,
    dataset: Dataset,
    reverse_url_name: str,
    *,
    content_attr_name: str = "unmatched_csv_content",
    url_attr_name: str = "unmatched_download_url",
) -> None:
    """Put a generated CSV and its download URL on the import result.

    Not cached here: the preview's dry run is rolled back, and a DB cache write made inside it goes
    with it. The admin caches the content once the import is over.
    """
    # Headers are copied from the uploaded file, so they need neutralising like the cells do.
    safe_dataset = Dataset(headers=[sanitize_csv_cell(str(header)) for header in dataset.headers or []])
    for row in dataset:
        safe_dataset.append([sanitize_csv_cell(str(cell)) for cell in row])

    csv_content = safe_dataset.export("csv")
    download_url = reverse(reverse_url_name, kwargs={"token": secrets.token_urlsafe(16)})
    # `Result` is a third-party import-export type with no extension hook;
    # dynamic attributes are used as a lightweight duck-typed contract.
    setattr(result, content_attr_name, csv_content)
    setattr(result, url_attr_name, download_url)


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: str) -> str:
    """Prefix formula-starting characters to prevent spreadsheet formula injection."""
    if value and value[0] in _FORMULA_PREFIXES:
        return f"'{value}"
    return value


def unsanitize_csv_cell(value: str) -> str:
    """Undo sanitize_csv_cell, so an exported CSV re-uploaded keeps its original values."""
    if value.startswith("'") and value[1:2] in _FORMULA_PREFIXES:
        return value[1:]
    return value


def normalize_csv_email(value: object) -> str:
    return normalize_str(value).lower()


def normalize_csv_name(value: object) -> str:
    # casefold() provides stronger Unicode-insensitive matching than lower().
    raw = normalize_str(value).casefold()
    return "".join(ch for ch in raw if ch.isalnum())


def parse_csv_bool(value: object) -> bool:
    normalized = normalize_str(value).lower()
    if not normalized:
        return False
    return normalized in {"1", "y", "yes", "true", "t", "active", "activemember", "active member"}


_MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
_ORDINAL = r"(?:st|nd|rd|th)?"
# The date in the ways spreadsheets and exports write it, with an optional time and zone behind it,
# which are ignored: the date is taken as written.
_CSV_DATE = re.compile(
    rf"""
    (?:
        (?P<first>\d{{1,4}}) (?P<sep>[-/.]) (?P<second>\d{{1,2}}) (?P=sep) (?P<third>\d{{1,4}})
      | (?P<basic>\d{{8}})
      | (?P<name_first>[a-z]+)\.?\ (?P<day_after>\d{{1,2}}){_ORDINAL},?\ (?P<year_after>\d{{2}}|\d{{4}})
      | (?P<before>\d{{1,4}}){_ORDINAL}[- ](?P<name_middle>[a-z]+)\.?,?[- ](?P<after>\d{{1,4}})
    )
    (?:
        [T ] (?:[01]?\d|2[0-3]) : [0-5]\d (?: :[0-5]\d (?:\.\d+)? )?
        (?:\ ?[ap]m)?
        (?:\ ?(?:z|utc|gmt)? (?:[+-]\d{{2}}(?::?\d{{2}})?)? )
    )?
    """,
    re.VERBOSE | re.IGNORECASE | re.ASCII,
)


def _month_number(name: str) -> int | None:
    name = name.lower()
    if name == "sept":
        return 9
    return next((number for number, month in enumerate(_MONTHS, start=1) if name in (month, month[:3])), None)


def _date_or_none(year: str, month: int | None, day: str) -> datetime.date | None:
    if len(year) not in (2, 4) or len(day) > 2 or month is None:
        return None
    # A two-digit year means the one within fifty years of today.
    full_year = int(year) if len(year) == 4 else dateutil_parser.parserinfo().convertyear(int(year))
    try:
        return datetime.date(full_year, month, int(day))
    except ValueError:
        return None


def _date_readings(match: re.Match[str]) -> list[datetime.date]:
    """Every date the matched text could mean: month first, day first, year first."""
    if basic := match["basic"]:
        candidates = [_date_or_none(basic[:4], int(basic[4:6]), basic[6:])]
    elif name := match["name_first"]:
        candidates = [_date_or_none(match["year_after"], _month_number(name), match["day_after"])]
    elif name := match["name_middle"]:
        month = _month_number(name)
        before, after = match["before"], match["after"]
        if len(before) == 4:
            candidates = [_date_or_none(before, month, after)]
        else:
            candidates = [_date_or_none(after, month, before)]
    else:
        first, second, third = match["first"], match["second"], match["third"]
        year_first = _date_or_none(first, int(second), third)
        # Nobody writes the day between a four-digit year and the month.
        if len(first) == 4:
            candidates = [year_first]
        else:
            candidates = [
                _date_or_none(third, int(first), second) if len(first) <= 2 else None,
                _date_or_none(third, int(second), first),
                year_first,
            ]
    return list(dict.fromkeys(date for date in candidates if date is not None))


def parse_csv_date(value: object) -> datetime.date | None:
    """The date a CSV cell states, None for an empty cell.

    Raises ValueError, with the words shown to the admin, for text that isn't a whole date or that
    could mean two dates: a guess would silently move a membership term by months.
    """
    raw = normalize_str(value)
    if not raw:
        return None

    match = _CSV_DATE.fullmatch(raw)
    readings = _date_readings(match) if match else []
    if not readings:
        raise ValueError("This isn't a date.")
    if len(readings) > 1:
        first, second = readings[:2]
        with_year = first.year != second.year
        raise ValueError(
            f"{format_calendar_date(first, with_year=with_year)} or "
            f"{format_calendar_date(second, with_year=with_year)}? Write the date as {second.isoformat()}."
        )
    return readings[0]


def parse_csv_datetime_utc(value: object) -> datetime.datetime | None:
    """A CSV date as midnight UTC, which the importers use for membership term boundaries."""
    parsed = parse_csv_date(value)
    return None if parsed is None else datetime.datetime.combine(parsed, datetime.time(), tzinfo=datetime.UTC)


def parse_csv_term(
    raw_start: str, raw_end: str
) -> tuple[datetime.datetime | None, datetime.datetime | None, str]:
    """A row's start and end, and why the first unreadable one of them refuses the row ("" if neither)."""
    parsed: list[datetime.datetime | None] = []
    error = ""
    for raw in (raw_start, raw_end):
        try:
            parsed.append(parse_csv_datetime_utc(raw))
        except ValueError as exc:
            parsed.append(None)
            error = error or str(exc)
    return parsed[0], parsed[1], error


def format_term(starts_at: datetime.datetime, expires_at: datetime.datetime) -> str:
    """A membership term as the import preview shows it: its UTC calendar dates."""
    start, end = (format_calendar_date(value.astimezone(datetime.UTC)) for value in (starts_at, expires_at))
    return f"{start} to {end}"


def decode_csv_bytes(raw: bytes) -> str:
    """Uploaded CSV bytes as text: UTF-8 (with or without BOM), else latin-1, which decodes anything."""
    for encoding in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def sniff_csv_dialect(text: str) -> type[csv.Dialect]:
    """The delimiter and quoting of an uploaded CSV, from its first lines.

    The header dropdowns, the row cap and the parser of the preview and confirm steps all use this,
    so they cannot disagree on how a file is split.
    """
    try:
        return csv.Sniffer().sniff(text[:_CSV_SNIFF_CHARS], delimiters=",;\t|")
    except csv.Error:
        return csv.excel


class SniffedCSV(base_formats.CSV):
    """CSV format that splits the file by its sniffed delimiter, not tablib's comma."""

    @override
    def create_dataset(self, in_stream: str | bytes, **kwargs: Any) -> Dataset:
        text = decode_csv_bytes(in_stream) if isinstance(in_stream, bytes) else in_stream
        return super().create_dataset(text, delimiter=sniff_csv_dialect(text).delimiter, **kwargs)


def extract_csv_headers_from_uploaded_file(uploaded: UploadedFile) -> list[str]:
    uploaded.seek(0)
    text = decode_csv_bytes(uploaded.read(_CSV_SNIFF_CHARS))
    uploaded.seek(0)

    if not text.strip():
        return []

    reader = csv.reader(io.StringIO(text, newline=""), sniff_csv_dialect(text))
    headers = next(reader, [])
    return [h.strip() for h in headers if str(h).strip()]


class CSVColumnImportForm(ImportForm):
    """Import form with a dropdown per CSV column, offering the uploaded file's headers.

    Subclasses map each `<logical name>_column` dropdown to its help text in column_fields;
    with_question_columns adds one for each membership question's answer. Their other declared
    fields are import options, which the confirm form and the resource receive by name.
    """

    column_fields: ClassVar[Mapping[str, str]] = {}
    with_question_columns: ClassVar[bool] = False

    @classmethod
    def column_field_names(cls) -> tuple[str, ...]:
        question_fields = MembershipRequestForm.all_question_specs() if cls.with_question_columns else ()
        return (*cls.column_fields, *(f"{spec.field_name}_column" for spec in question_fields))

    @classmethod
    def option_field_names(cls) -> tuple[str, ...]:
        return tuple(name for name in cls.base_fields if name not in ImportForm.base_fields)

    def clean_import_file(self) -> UploadedFile:
        uploaded = self.cleaned_data["import_file"]
        uploaded.seek(0)
        text = decode_csv_bytes(uploaded.read())
        uploaded.seek(0)

        # The header row counts too; reading one row past the cap is enough to know the file is over it.
        max_rows = settings.CSV_IMPORT_MAX_ROWS
        reader = csv.reader(io.StringIO(text, newline=""), sniff_csv_dialect(text))
        if sum(1 for _ in itertools.islice(reader, max_rows + 2)) > max_rows + 1:
            raise forms.ValidationError(f"The file has more than {max_rows:,} rows; split it into smaller files.")
        return uploaded

    @override
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        format_field = self.fields.get("format")
        if format_field is not None and len(format_field.choices) == 1:
            format_field.initial = format_field.choices[0][0]
            format_field.widget = forms.HiddenInput()

        for field_name, help_text in self.column_fields.items():
            self.fields[field_name] = forms.ChoiceField(required=False, choices=[AUTO_DETECT_CHOICE], help_text=help_text)
        # The column dropdowns follow the membership type, ahead of the import options.
        self.order_fields([*ImportForm.field_order, "membership_type", *self.column_fields])

        if self.with_question_columns:
            # Always shown; choices are filled client-side (JS) and below once a file is posted.
            for spec in MembershipRequestForm.all_question_specs():
                field = forms.ChoiceField(
                    required=False,
                    choices=[AUTO_DETECT_CHOICE],
                    label=f"{spec.name} answer column",
                    help_text=(
                        "Optional: select which CSV column contains the answer for this membership question. "
                        "Leave as Auto-detect to infer."
                    ),
                )
                field.widget.attrs["data-preferred-norms"] = "|".join(
                    filter(None, map(norm_csv_header, spec.csv_header_candidates))
                )
                self.fields[f"{spec.field_name}_column"] = field

        uploaded = self.files.get("import_file")
        if uploaded is None:
            return
        try:
            headers = extract_csv_headers_from_uploaded_file(uploaded)
        except Exception:
            logger.exception("Unable to read CSV headers for import form dropdowns", extra=current_exception_log_fields())
            return
        if headers:
            set_form_column_field_choices(form=self, field_names=self.column_field_names(), headers=headers)


class CSVColumnConfirmImportForm(ConfirmImportForm):
    """Confirm form that carries the import form's column choices and options, hidden, to the import."""

    import_form_class: ClassVar[type[CSVColumnImportForm]]

    # Comma-separated CSV row numbers, ticked in the preview. Never defaults to "all": an empty
    # selection must import nothing, so it is rejected instead.
    selected_row_numbers = forms.CharField(
        widget=forms.HiddenInput,
        error_messages={"required": "Select at least one row to import (upload the file again to review it)."},
    )

    def clean_selected_row_numbers(self) -> list[int]:
        try:
            numbers = {int(part) for part in self.cleaned_data["selected_row_numbers"].split(",")}
        except ValueError:
            raise forms.ValidationError("The selected rows are not valid row numbers.") from None
        if min(numbers) < 1:
            raise forms.ValidationError("The selected rows are not valid row numbers.")
        return sorted(numbers)

    @override
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name in self.import_form_class.option_field_names():
            field = self.import_form_class.base_fields[name]
            if isinstance(field, forms.ModelChoiceField):
                self.fields[name] = forms.ModelChoiceField(
                    queryset=field.queryset, required=field.required, widget=forms.HiddenInput
                )
            else:
                self.fields[name] = forms.BooleanField(required=False, widget=forms.HiddenInput)
        for name in self.import_form_class.column_field_names():
            self.fields[name] = forms.CharField(required=False, widget=forms.HiddenInput)


@dataclass(frozen=True)
class RowDecision:
    """What an importer decided to do with one CSV row ("IMPORT" or "SKIP") and why."""

    decision: str
    reason: str


class OrganizationPreviewRowMixin:
    """Shows every row of an organization-backed import, including skipped ones, in the preview.

    import-export only gives a row an instance once it was loaded or created; the preview columns read
    their values from the instance, so rows without one get a blank Organization to carry them.
    """

    def _populate_preview_fields(self, instance: Organization, row: Any) -> None:
        raise NotImplementedError

    def import_row(self, row: Any, instance_loader: Any, **kwargs: Any) -> Any:
        row_result = super().import_row(row, instance_loader, **kwargs)
        if row_result.instance is None:
            row_result.instance = Organization()
        self._populate_preview_fields(row_result.instance, row)
        return row_result


class CSVImportResourceMixin:
    """Header resolution and cell access shared by the CSV import resources.

    Column overrides are keyed by the import form's `<logical name>_column` field names.
    """

    _column_overrides: Mapping[str, str]
    _headers: list[str]
    _header_by_norm: dict[str, str]
    _resolved_headers: dict[str, str | None]

    def _resolve_headers(self, dataset: Dataset, column_aliases: Mapping[str, Sequence[str]]) -> None:
        headers = list(dataset.headers or [])
        if not headers:
            raise ValueError("CSV has no headers")
        self._headers = headers
        self._header_by_norm = {norm_csv_header(header): header for header in headers if header}
        self._resolved_headers = {
            name: self._resolve_header(f"{name}_column", *aliases) for name, aliases in column_aliases.items()
        }

    def _resolve_header(self, field_name: str, *fallbacks: str) -> str | None:
        return resolve_column_header(field_name, self._headers, self._header_by_norm, self._column_overrides, *fallbacks)

    @staticmethod
    def _cell(row: Mapping[str, object], header: str) -> str:
        return unsanitize_csv_cell(normalize_str(row.get(header)))

    def _row_value(self, row: Mapping[str, object], logical_name: str) -> str:
        header = self._resolved_headers.get(logical_name)
        return self._cell(row, header) if header else ""


class MembershipCSVImportMixin(CSVImportResourceMixin):
    """Question answers, batch ids and operator logging shared by the membership CSV import resources.

    Logs go to the subclass module's logger, under log_label.
    """

    log_label: ClassVar[str]
    _membership_type: MembershipType
    _question_header_by_name: dict[str, str]
    _import_batch_id: uuid.UUID | None
    _decision_counts: dict[str, int]
    _skip_reason_counts: dict[str, int]
    _unmatched: list[dict[str, str]]

    def _resolve_question_headers(self) -> None:
        self._question_header_by_name = {
            spec.name: header
            for spec in MembershipRequestForm.question_specs_for_membership_type(self._membership_type)
            if (header := self._resolve_header(f"{spec.field_name}_column", *spec.csv_header_candidates))
        }

    def _row_responses(self, row: Mapping[str, object]) -> list[dict[str, str]]:
        """The row's answers to the membership type's questions."""
        responses: list[dict[str, str]] = []
        for spec in MembershipRequestForm.question_specs_for_membership_type(self._membership_type):
            header = self._question_header_by_name.get(spec.name)
            if not header:
                continue
            value = self._cell(row, header)
            if value or spec.required:
                responses.append({spec.name: value})
        return responses

    def _row_error_identity(self, row: Any) -> str:
        """Identifies the CSV row of a row exception in the logs."""
        raise NotImplementedError

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._decision_counts = {}
        self._skip_reason_counts = {}

    def _tally_decision(self, row_decision: RowDecision) -> None:
        """Counts a row's decision (and skip reason) for the operator summary in `_log_import_result`."""
        self._decision_counts[row_decision.decision] = self._decision_counts.get(row_decision.decision, 0) + 1
        if row_decision.decision != "IMPORT" and row_decision.reason:
            self._skip_reason_counts[row_decision.reason] = self._skip_reason_counts.get(row_decision.reason, 0) + 1

    def import_data(self, dataset: Dataset, dry_run: bool = False, raise_errors: bool = False, **kwargs: Any) -> Any:
        self._decision_counts = {}
        self._skip_reason_counts = {}
        if not dry_run:
            self._import_batch_id = uuid.uuid4()
        rows_total = len(dataset)

        result: Any | None = None
        outcome = "applied"
        try:
            result = super().import_data(dataset, dry_run=dry_run, raise_errors=raise_errors, **kwargs)
            return result
        except Exception:
            outcome = "failed"
            raise
        finally:
            if not dry_run:
                rows_applied = 0
                rows_failed = rows_total if outcome == "failed" else 0
                if result is not None:
                    totals = get_result_totals(result)
                    rows_applied = sum(int(totals.get(key, 0)) for key in ("new", "update", "delete"))
                    rows_failed = int(totals.get("error", 0)) + int(totals.get("invalid", 0))

                fields = {
                    "event": "astra.membership.csv_import.batch_applied",
                    "component": "membership",
                    "outcome": outcome,
                    "correlation_id": str(self._import_batch_id),
                    "batch_id": self._import_batch_id,
                    "rows_total": rows_total,
                    "rows_applied": rows_applied,
                    "rows_failed": rows_failed,
                }
                logging.getLogger(type(self).__module__).info(
                    " ".join(f"{key}={value}" for key, value in fields.items()), extra=fields
                )
            self._import_batch_id = None

    def _log_import_result(self, result: Any, *, dry_run: bool) -> None:
        resource_logger = logging.getLogger(type(self).__module__)
        totals = get_result_totals(result)
        if totals:
            resource_logger.info(
                "%s result totals: %s", self.log_label, " ".join(f"{key}={totals[key]}" for key in sorted(totals))
            )

        # Per-row tracebacks live on Result.row_errors, not on RowResult; surface them at ERROR
        # so operators can see why totals include error=N.
        row_errors = get_result_row_errors(result)
        limit = 25
        for row_number, error in row_errors[:limit]:
            # Error objects differ across import-export versions.
            try:
                identity = self._row_error_identity(getattr(error, "row", None))
            except Exception:  # noqa: BLE001  only labels an error line in the log; never fail the report for it
                identity = ""
            resource_logger.error(
                "%s: row exception row=%s %s exc=%r\n%s",
                self.log_label,
                row_number,
                identity,
                getattr(error, "error", None),
                getattr(error, "traceback", ""),
            )
        if len(row_errors) > limit:
            resource_logger.error("%s: %d more row exceptions not shown", self.log_label, len(row_errors) - limit)

        # Summarize outcomes to make it easy to diagnose why a run is all "SKIP".
        if self._decision_counts:
            resource_logger.info(
                "%s summary: %s unmatched=%d dry_run=%s",
                self.log_label,
                " ".join(f"{key}={self._decision_counts[key]}" for key in sorted(self._decision_counts)),
                len(self._unmatched),
                dry_run,
            )
        if self._skip_reason_counts:
            top = sorted(self._skip_reason_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
            resource_logger.info(
                "%s skip reasons (top %d): %s",
                self.log_label,
                len(top),
                "; ".join(f"{reason} ({count})" for reason, count in top),
            )
