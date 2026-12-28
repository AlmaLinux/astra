import { describe, expect, it } from "vitest";

import csvFixtures from "../../../../astra_app/core/tests/data/csv_cell_sanitization.json";
import { csvLine, sanitizeCsvCell } from "../csv";

describe("sanitizeCsvCell", () => {
  // Same fixtures as core.tests.test_csv_import_utils: the browser and server rules must agree.
  it.each(csvFixtures.cases)("neutralises formulas like the server: $name", ({ input, expected }) => {
    expect(sanitizeCsvCell(input)).toBe(expected);
  });
});

describe("csvLine", () => {
  it("quotes every cell, doubles embedded quotes and neutralises formulas", () => {
    expect(csvLine(['say "hi"', "=1+1", "a,b"])).toBe('"say ""hi""","\'=1+1","a,b"');
  });

  it("leaves numbers as they are, so spreadsheets still read them as numbers", () => {
    // A negative number as text would be taken for a formula.
    expect(csvLine([-5000, "x"])).toBe('"-5000","x"');
  });
});
