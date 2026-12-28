import { describe, expect, it } from "vitest";

import { countryDisplayName } from "../countryName";

describe("countryDisplayName", () => {
  it.each([
    [" es ", "Spain"],
    ["", ""],
    // Intl throws on this; a profile must still render with what FreeIPA holds.
    ["Espana", "ESPANA"],
  ])("names %s", (code, name) => {
    expect(countryDisplayName(code)).toBe(name);
  });
});
