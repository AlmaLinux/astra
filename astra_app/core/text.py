"""Text helpers with no Django or app dependencies, importable from any module."""


def normalize_str(value: object) -> str:
    """The stripped text of *value*, "" for None.

    For input boundaries (request data, FreeIPA attributes, CSV cells, webhook payloads), where a value
    may be missing, non-text or padded. Values Astra already cleaned (form `cleaned_data`, model fields,
    settings) need no normalising.
    """
    if value is None:
        return ""
    return str(value).strip()


def normalize_email_domain(domain: str) -> str:
    """The lowercase ASCII form of an email or DNS domain; raises UnicodeError when it has none.

    Full-width and other look-alike spellings are delivered to the ASCII domain, so compare only this form.
    """
    return domain.strip().encode("idna").decode("ascii").lower()
