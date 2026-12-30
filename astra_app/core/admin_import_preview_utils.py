from collections.abc import Sequence
from typing import Any

from django import forms


def build_import_preview_context(*, rows: Sequence[Any]) -> dict[str, Any]:
    """Group the dry run's `RowResult`s into rows to import and rows to skip.

    A row's number is its 1-based position in the uploaded dataset, which is what
    `BaseCsvImportAdmin.process_dataset` selects by (`dataset[number - 1]`). `rows` must therefore be
    every row of the result in dataset order; rows that are neither valid nor skipped (errors) keep
    their position but are not listed.
    """
    listed: list[Any] = []
    matches: list[Any] = []
    skipped: list[Any] = []
    match_row_numbers: list[int] = []
    default_selected_row_numbers: list[int] = []

    for astra_row_number, row_result in enumerate(rows, start=1):
        if not row_result.is_valid():
            continue
        listed.append(row_result)
        instance = row_result.instance
        row_result.astra_row_number = astra_row_number

        if not row_result.is_skip():
            matches.append(row_result)
            match_row_numbers.append(astra_row_number)
            # Duck-typed: only some importers flag matches the admin must tick deliberately.
            if not (instance is not None and getattr(instance, "needs_review", False)):
                default_selected_row_numbers.append(astra_row_number)
        else:
            skipped.append(row_result)

    return {
        # Matches and skipped together, in the file's order.
        "rows": listed,
        "matches": matches,
        "skipped": skipped,
        "match_row_numbers": sorted(set(match_row_numbers)),
        "default_selected_row_numbers": sorted(set(default_selected_row_numbers)),
        "preview_summary": {
            "total": len(listed),
            "to_import": len(matches),
            "skipped": len(skipped),
        },
    }


def build_result_preview_transport(*, result: Any) -> dict[str, Any]:
    preview_context = build_import_preview_context(rows=result.rows)

    return {
        **preview_context,
        "all_match_row_numbers_csv": ",".join(str(n) for n in preview_context["match_row_numbers"]),
        "default_selected_row_numbers_csv": ",".join(str(n) for n in preview_context["default_selected_row_numbers"]),
    }


def apply_selected_row_numbers_initial(confirm_form: forms.Form, selected_row_numbers: str) -> None:
    if not selected_row_numbers:
        return

    confirm_form.initial["selected_row_numbers"] = selected_row_numbers
    confirm_form.fields["selected_row_numbers"].initial = selected_row_numbers
