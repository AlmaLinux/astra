/** The English name of a country code, the code itself when it has none, or "" for no code. */
export function countryDisplayName(countryCode: string): string {
  const normalizedCode = String(countryCode || "").trim().toUpperCase();
  if (!normalizedCode) {
    return "";
  }

  try {
    const displayNames = new Intl.DisplayNames(["en"], { type: "region" });
    return displayNames.of(normalizedCode) || normalizedCode;
  } catch {
    // Intl throws on anything that is not shaped like a region code.
    return normalizedCode;
  }
}
