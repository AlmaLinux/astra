// A cell starting with one of these is evaluated as a formula by spreadsheets.
const FORMULA_LEADS = ["=", "+", "-", "@", "\t", "\r"];

/**
 * Prefix a formula-starting cell with `'` so spreadsheets show it as text. The same rule as
 * `core.csv_import_utils.sanitize_csv_cell`; both are tested against
 * astra_app/core/tests/data/csv_cell_sanitization.json.
 */
export function sanitizeCsvCell(value: string): string {
  return FORMULA_LEADS.includes(value.charAt(0)) ? `'${value}` : value;
}

/** One CSV line with every cell quoted. Numbers are not text, so they are left unprefixed. */
export function csvLine(cells: Array<string | number>): string {
  return cells
    .map((cell) => `"${(typeof cell === "number" ? String(cell) : sanitizeCsvCell(cell)).replaceAll('"', '""')}"`)
    .join(",");
}
