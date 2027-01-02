"""Text helpers with no Django or app dependencies, importable from any module."""

import datetime
import unicodedata


def format_calendar_date(value: datetime.date, *, with_year: bool = True) -> str:
    """A date in the one style Astra shows it: "Mar 6, 2026", or "Mar 6" without the year."""
    day = f"{value:%b} {value.day}"
    return f"{day}, {value.year}" if with_year else day


def normalize_str(value: object) -> str:
    """The stripped text of *value*, "" for None.

    For input boundaries (request data, FreeIPA attributes, CSV cells, webhook payloads), where a value
    may be missing, non-text or padded. Values Astra already cleaned (form `cleaned_data`, model fields,
    settings) need no normalising.
    """
    if value is None:
        return ""
    return str(value).strip()


def normalized_identifier(identifier: object) -> str:
    """A typed username or email address in the one spelling that throttles and logs use for it."""
    return unicodedata.normalize("NFKC", normalize_str(identifier)).lower()


def normalize_email_domain(domain: str) -> str:
    """The lowercase ASCII form of an email or DNS domain; raises UnicodeError when it has none.

    Full-width and other look-alike spellings are delivered to the ASCII domain, so compare only this form.
    """
    return domain.strip().encode("idna").decode("ascii").lower()
