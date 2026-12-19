import { describe, expect, it } from "vitest";

import { safeExternalHref } from "../externalLinks";

describe("safeExternalHref", () => {
  it.each([
    ["javascript:alert(1)"],
    ["JaVaScRiPt:alert(1)"],
    ["data:text/html,<script>alert(1)</script>"],
    ["vbscript:msgbox(1)"],
    ["ftp://example.com/file"],
    ["//"],
    ["   "],
    [""],
  ])("refuses %s", (value) => {
    expect(safeExternalHref(value)).toBeNull();
  });

  it("keeps http and https URLs", () => {
    expect(safeExternalHref("https://example.com/a?b=1")).toBe("https://example.com/a?b=1");
    expect(safeExternalHref(" http://example.com ")).toBe("http://example.com");
  });

  it("upgrades protocol-relative and bare hosts to https", () => {
    expect(safeExternalHref("//example.com/x")).toBe("https://example.com/x");
    expect(safeExternalHref("example.com/x")).toBe("https://example.com/x");
  });
});
