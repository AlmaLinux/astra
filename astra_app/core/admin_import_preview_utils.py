from collections.abc import Sequence
from typing import Any

from django import forms

from core.csv_import_utils import get_result_rows


def build_import_preview_context(
    *,
    valid_rows: Sequence[Any],
    instance_decision_attr: str,
) -> dict[str, Any]:
    matches: list[Any] = []
    skipped: list[Any] = []
    match_row_numbers: list[int] = []
    default_selected_row_numbers: list[int] = []

    for index, row_result in enumerate(valid_rows, start=1):
        instance = row_result.instance if hasattr(row_result, "instance") else None
        import_type = str(getattr(row_result, "import_type", "") or "")
        if import_type:
            is_match = import_type != "skip"
        elif instance is not None and hasattr(instance, instance_decision_attr):
            is_match = getattr(instance, instance_decision_attr) == "IMPORT"
        else:
            is_match = False

        row_number = getattr(row_result, "number", None)
        if row_number is None:
            row_number = getattr(getattr(row_result, "row", None), "number", None)
        if row_number is None:
            row_number = getattr(getattr(row_result, "original", None), "number", None)
        if row_number is None:
            row_number = index

        try:
            astra_row_number = int(row_number)
        except (TypeError, ValueError):
            astra_row_number = index
        row_result.astra_row_number = astra_row_number

        if is_match:
            matches.append(row_result)
            match_row_numbers.append(astra_row_number)
            # Duck-typed: only some importers flag matches the admin must tick deliberately.
            if not (instance is not None and getattr(instance, "needs_review", False)):
                default_selected_row_numbers.append(astra_row_number)
        else:
            skipped.append(row_result)

    return {
        "matches": matches,
        "skipped": skipped,
        "match_row_numbers": sorted(set(match_row_numbers)),
        "default_selected_row_numbers": sorted(set(default_selected_row_numbers)),
        "preview_summary": {
            "total": len(valid_rows),
            "to_import": len(matches),
            "skipped": len(skipped),
        },
    }


def build_result_preview_transport(
    *,
    result: Any,
    instance_decision_attr: str,
    fallback_attr_name: str | None = None,
) -> dict[str, Any]:
    preview_context = build_import_preview_context(
        valid_rows=get_result_rows(result, "valid_rows", fallback_attr_name=fallback_attr_name),
        instance_decision_attr=instance_decision_attr,
    )

    return {
        **preview_context,
        "all_match_row_numbers_csv": ",".join(str(n) for n in preview_context["match_row_numbers"]),
        "default_selected_row_numbers_csv": ",".join(str(n) for n in preview_context["default_selected_row_numbers"]),
    }


def apply_selected_row_numbers_initial(confirm_form: forms.Form, selected_row_numbers: str) -> None:
    if not selected_row_numbers:
        return

    confirm_form.initial["selected_row_numbers"] = selected_row_numbers
    if "selected_row_numbers" in confirm_form.fields:
        confirm_form.fields["selected_row_numbers"].initial = selected_row_numbers
