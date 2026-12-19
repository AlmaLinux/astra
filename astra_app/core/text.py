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
