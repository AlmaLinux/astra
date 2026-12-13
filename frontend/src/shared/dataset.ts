// Parsers for the string values Django templates put in data-* attributes.

/** The attribute's trimmed value; "" when it is missing. */
export function readDatasetString(value: string | undefined): string {
  return (value ?? "").trim();
}

export function readDatasetBoolean(value: string | undefined): boolean {
  return (value ?? "").trim().toLowerCase() === "true";
}

export function readDatasetPositiveInt(value: string | undefined): number | null {
  const parsed = Number.parseInt(value ?? "", 10);
  return Number.isNaN(parsed) || parsed < 1 ? null : parsed;
}
