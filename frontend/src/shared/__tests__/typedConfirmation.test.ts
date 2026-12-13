import { describe, expect, it } from "vitest";

import { typedConfirmationMatches } from "../typedConfirmation";

// These cases mirror core.views_utils.typed_confirmation_matches, which the server applies again.
describe("typedConfirmationMatches", () => {
  it("ignores case and surrounding whitespace", () => {
    expect(typedConfirmationMatches("  board ELECTION ", "Board election")).toBe(true);
  });

  it("folds case the way Python's casefold does", () => {
    expect(typedConfirmationMatches("STRASSE", "Straße")).toBe(true);
  });

  it("rejects canonically equivalent but differently encoded text, as the server does", () => {
    expect(typedConfirmationMatches("Élection", "Élection")).toBe(false);
  });

  it("rejects a different name", () => {
    expect(typedConfirmationMatches("Board", "Board election")).toBe(false);
  });

  it("never matches an empty expected value", () => {
    expect(typedConfirmationMatches("", "")).toBe(false);
    expect(typedConfirmationMatches("  ", " ")).toBe(false);
  });
});
