/**
 * Whether a "type the name to confirm" value matches, ignoring case and surrounding spaces.
 *
 * Mirrors the server check (core.views_utils.typed_confirmation_matches) so the submit button only
 * enables for values the server accepts. Upper- then lower-casing approximates Python's casefold
 * (e.g. "ß" -> "ss"); there is deliberately no Unicode normalization because the server does none.
 */
export function typedConfirmationMatches(typed: string, expected: string): boolean {
  const expectedValue = expected.trim();
  return expectedValue !== "" && caseFold(typed.trim()) === caseFold(expectedValue);
}

function caseFold(value: string): string {
  return value.toUpperCase().toLowerCase();
}
